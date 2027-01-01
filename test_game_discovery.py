"""Loopback FTP regression tests for Manage games."""

import logging
import struct
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from pyftpdlib.authorizers import DummyAuthorizer
from pyftpdlib.handlers import FTPHandler
from pyftpdlib.servers import FTPServer

from console_scan import PUBLIC, scan
from test_store import make_game


class DiscoveryTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        auth = DummyAuthorizer()
        auth.add_user("test", "test", str(self.root), perm="elr")

        class Handler(FTPHandler):
            authorizer = auth

        self.addCleanup(logging.disable, logging.root.manager.disable)
        logging.disable(logging.INFO)
        server = FTPServer(("127.0.0.1", 0), Handler)
        self.settings = (*server.socket.getsockname(), "test", "test")
        stop = threading.Event()

        def serve():
            while not stop.is_set():
                server.serve_forever(timeout=0.01, blocking=False, handle_exit=False)

        worker = threading.Thread(target=serve, daemon=True)
        worker.start()
        self.addCleanup(server.close_all)
        self.addCleanup(worker.join, 2)
        self.addCleanup(stop.set)
        catalog = patch("console_scan.catalog_paths", return_value=[])
        self.addCleanup(catalog.stop)
        self.catalog = catalog.start()

    def game(self, path):
        folder = self.root / path
        folder.mkdir(parents=True)
        raw = bytearray(256)
        raw[:4] = b"XEX2"
        struct.pack_into(">I", raw, 8, len(raw))
        struct.pack_into(">III", raw, 20, 1, 0x40006, 64)
        raw[76:80] = bytes.fromhex("415608CB")
        (folder / "Default.XEX").write_bytes(raw)
        return "/" + path + "/Default.XEX"

    def test_discs_and_grouped_games(self):
        paths = {
            self.game("Hdd1/Games/Игра/Disc 1"),
            self.game("Hdd1/Games/Игра/Disc 2"),
            self.game("Usb0/GAMES/Action/Series/Game"),
            self.game("Usb1/Content/GAMES_FREEBOT/Group/Game"),
            self.game("Hdd1/Games/Normal"),
        }
        self.game("Hdd1/Games/Normal/assets")
        self.game("Hdd1/XMTrash/Removed")
        self.game("Hdd1/Content/E0000123456789AB/Save")
        self.catalog.return_value = [("415608CB", "Games/Игра/Disc 1/default.xex", "A")]
        items, errors = scan(self.settings)
        self.assertFalse(errors)
        self.assertCountEqual([x.location for x in items], paths)
        self.assertTrue(all(x.title == "415608CB" and not x.issue for x in items))

    def test_id_folders(self):
        paths = [
            self.game("Hdd1/Content/" + PUBLIC + "/415608CB/XEX"),
            self.game("Usb0/Content/GAMES_FREEBOT/415608CB"),
            self.game("Usb1/Content/GAMES_FREEBOT/415608CB/XEX"),
        ]
        items, errors = scan(self.settings)
        self.assertFalse(errors)
        self.assertCountEqual([x.location for x in items], paths)

    def test_standard_and_nested_god(self):
        make_game(self.root / "Hdd1/Content" / PUBLIC)
        make_game(self.root / "Usb1/Games/Collection")
        items, errors = scan(self.settings)
        self.assertFalse(errors)
        self.assertCountEqual([x.folder[0] for x in items], ["Hdd1", "Usb1"])
        self.assertTrue(all(x.kind == "GOD" and not x.issue for x in items))

    def test_broken_tagged_install(self):
        (self.root / "Usb0/Content/GAMES_FREEBOT/Game [415608CB]").mkdir(parents=True)
        (item,), errors = scan(self.settings)
        self.assertFalse(errors)
        self.assertTrue(item.issue)
        self.assertEqual(item.title, "415608CB")
