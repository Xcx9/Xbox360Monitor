"""Offline cover selection and conversion checks."""

import json
import tempfile
import unittest
from array import array
from io import BytesIO
from pathlib import Path
from unittest.mock import patch

from PIL import Image

from store_art import PACKAGE, candidates, prepare, read_asset


class ArtworkTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.title = "415608CB"

    def test_usb_cover_queue_accepts_language_tag_not_paths(self):
        key = "545407D8_ABCDEF012345678RUS1C"
        self.assertEqual(PACKAGE.fullmatch(key).groups(), tuple(key.split("_")))
        for invalid in ("../", "A/B", "A\\B", "A\nB", "A B", "АБВ"):
            self.assertIsNone(PACKAGE.fullmatch(key.replace("RUS", invalid)))
        self.assertIsNone(PACKAGE.fullmatch(key.replace("545407D8", "545407G8")))

    def test_exact_match_https_and_priority(self):
        def row(n, official, rating):
            return {
                "titleid": "415608cb",
                "url": f"http://assets.xboxunity.net/api/boxart/{n}",
                "official": official,
                "rating": str(rating),
            }

        values = [
            row(1, False, 14),
            row(2, True, 0),
            row(3, True, 4),
            dict(row(4, True, 99), titleid="415608CC"),
            dict(row(5, True, 99), url="https://invalid/"),
        ]
        with patch("store_art.fetch", return_value=json.dumps(values)):
            self.assertEqual(
                candidates(self.title),
                [f"https://assets.xboxunity.net/api/boxart/{i}" for i in [3, 2, 1]],
            )

    def test_decode_full_and_extract_front(self):
        image = Image.new("RGB", (900, 600), "blue")
        image.paste("red", (465, 0, 900, 600))
        stream = BytesIO()
        image.save(stream, format="PNG")
        with (
            patch("store_art.candidates", return_value=["first", "second"]),
            patch("store_art.fetch", side_effect=[b"bad", stream.getvalue()]),
        ):
            self.assertEqual(prepare(self.root, self.title, True), "Готова")
        payload = read_asset(self.root / "aurora" / "415608CB.asset")
        blocks = array("H", payload[2048:])
        blocks.byteswap()
        decoded = Image.frombytes(
            "RGBA", (1024, 640), blocks.tobytes(), "bcn", (3, "DXT5")
        )
        self.assertGreater(decoded.getpixel((55, 510))[2], 245)
        self.assertGreater(decoded.getpixel((890, 510))[0], 245)
        with Image.open(self.root / "415608CB.jpg") as jpg:
            self.assertGreater(jpg.getpixel((1, 1))[0], 245)
        self.assertEqual(prepare(self.root, self.title, False), "Готова")

    def test_offline_no_download_or_replacement(self):
        front = self.root / "415608CB.jpg"
        front.write_bytes(b"personal")
        with patch("store_art.fetch") as fetch:
            self.assertEqual(prepare(self.root, self.title, False), "Сеть отключена")
            Image.new("RGB", (900, 600), "red").save(self.root / "415608CB-full.png")
            self.assertEqual(prepare(self.root, self.title, False), "Готова")
            fetch.assert_not_called()
        self.assertEqual(front.read_bytes(), b"personal")
        with self.assertRaises(ValueError):
            prepare(self.root, "../input", True)
