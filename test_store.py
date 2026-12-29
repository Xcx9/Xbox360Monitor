"""Loopback-only tests of the exact download protocol used by the console."""

import hashlib
import os
import tempfile
import unittest
from http.client import HTTPConnection
from pathlib import Path
from unittest.mock import patch

from store import StoreServer, route_ip, scan

LOCAL = "127.0.0.1"


def make_game(root):
    folder = root / "415608CB" / "00007000"
    folder.mkdir(parents=True)
    file = folder / "0123456789ABCDEF1234"
    raw = bytearray(45056)
    raw[:4] = b"LIVE"
    raw[0x344:0x348] = (0x7000).to_bytes(4)
    raw[0x360:0x364] = bytes.fromhex("415608CB")
    raw[0x39D:0x3A1] = (1).to_bytes(4)
    file.write_bytes(raw)
    data = file.with_suffix(".data")
    data.mkdir()
    part = data / "Data0000"
    part.write_bytes(bytes(range(256)) * 3000)
    for path in (part, file):
        os.utime(path, (100, 100))
    return file, part


class StoreTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.header, self.part = make_game(self.root)

    def test_scanner(self):
        (self.header.parent / "other.txt").write_text("private")
        items, errors = scan([self.root, self.header.parent])
        self.assertFalse(errors)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0].parts[-1].path, self.header.resolve())
        self.assertEqual(items[0].size, 45056 + 768000)
        self.part.rename(self.part.with_name("Data0001"))
        games, errors = scan([self.root])
        self.assertFalse(games)
        self.assertTrue(errors)

    def test_downloading_files_are_not_published(self):
        games, _ = scan([self.root])
        self.assertTrue(games[0].ready_to_serve())
        self.part.touch()
        games, _ = scan([self.root])
        self.assertFalse(games[0].ready_to_serve())
        header = bytearray(self.header.read_bytes())
        header[0x3A1:0x3A9] = (self.part.stat().st_size + 1).to_bytes(8)
        self.header.write_bytes(header)
        self.assertFalse(scan([self.root])[0])

    def test_symlink_and_mismatched_title(self):
        self.part.unlink()
        self.part.symlink_to(self.header)
        self.assertFalse(scan([self.root])[0])
        self.part.unlink()
        self.part.write_bytes(b"part")
        self.header.parent.parent.rename(self.root / "454109EE")
        self.assertFalse(scan([self.root])[0])
        with self.assertRaises(ValueError):
            route_ip("203.0.113.1")

    def test_http(self):
        games, _ = scan([self.root])
        server = StoreServer(LOCAL, games, port=0)
        server.start()
        self.addCleanup(server.stop)

        def get(url, method="GET"):
            conn = HTTPConnection(*server.server_address, timeout=3)
            try:
                conn.request(method, url)
                response = conn.getresponse()
                return response.status, response.read()
            finally:
                conn.close()

        key = games[0].key
        status, catalog = get("/games.txt")
        self.assertEqual(status, 200)
        self.assertIn(f"{key}|2|813056|768000|".encode(), catalog)
        self.assertNotIn(str(self.root).encode(), catalog)
        self.assertTrue(catalog.endswith(b"\nEND\n"))
        for i, path in enumerate((self.part, self.header)):
            content = path.read_bytes()
            self.assertEqual(get(f"/file/{key}/{i}"), (200, content))
            self.assertEqual(
                get(f"/size/{key}/{i}"),
                (200, f"{len(content)} {hashlib.sha1(content).hexdigest()}\n".encode()),
            )
        for path in ("/", "/../store.py", "/file/unknown/0", f"/file/{key}/2"):
            self.assertEqual(get(path)[0], 404)
        self.assertEqual(get("/games.txt", "POST")[0], 501)
        self.part.write_bytes(b"changed")
        self.assertEqual(get(f"/file/{key}/0")[0], 409)
        from unittest.mock import Mock

        self.assertFalse(server.verify_request(Mock(), ("127.0.0.2", 12345)))

    def test_prefetch_and_revalidation(self):
        games, _ = scan([self.root])
        game = games[0]
        server = StoreServer(LOCAL, games, port=0)
        self.addCleanup(server.stop)
        with game.parts[0].open() as stream:
            server.checksum(game, 0, stream)
        if os.name == "nt":
            self.assertIsNone(server.prefetched)
            return
        server.prefetched[1].result(timeout=3)
        with (
            game.parts[1].open() as stream,
            patch(
                "store.hashlib.file_digest",
                side_effect=AssertionError("unexpected reread"),
            ),
        ):
            self.assertEqual(
                server.checksum(game, 1, stream),
                hashlib.sha1(self.header.read_bytes()).hexdigest(),
            )
        # A same-size edit with restored mtime must never reuse the old checksum.
        raw = self.header.read_bytes()[:-1] + b"x"
        self.header.write_bytes(raw)
        os.utime(self.header, (100, 100))
        with game.parts[1].open() as stream:
            self.assertEqual(
                server.checksum(game, 1, stream), hashlib.sha1(raw).hexdigest()
            )
