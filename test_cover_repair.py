"""Loopback FTP regression tests for Aurora cover repair."""

import logging
import ftplib
import sqlite3
import tempfile
import threading
import unittest
from io import BytesIO
from pathlib import Path
from unittest.mock import patch

from PIL import Image
from pyftpdlib.authorizers import DummyAuthorizer
from pyftpdlib.handlers import FTPHandler
from pyftpdlib.servers import FTPServer

import store_art as art


class CoverRepairTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        auth = DummyAuthorizer()
        auth.add_user("test", "test", str(self.root), perm="elrwfd")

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
        self.local = self.root / "pc"
        self.data = self.root / "Game/Data"
        db_path = self.data / "Databases/content.db"
        db_path.parent.mkdir(parents=True)
        self.db = sqlite3.connect(db_path)
        self.addCleanup(self.db.close)
        self.db.execute("CREATE TABLE ContentItems(Id,TitleId,TitleName)")
        self.title = "415608CB"
        self.names = {}

    def add(self, idx, old=None, title=None):
        title = title or self.title
        with self.db:
            self.db.execute(
                "INSERT INTO ContentItems VALUES(?,?,?)",
                (idx, int(title, 16), "Game " + title),
            )
        folder = self.data / "GameData" / f"{title}_{idx:08X}"
        folder.mkdir(parents=True)
        (folder / f"BG{title}.asset").write_bytes(b"background")
        path = folder / f"GC{title}.asset"
        if old is not None:
            path.write_bytes(old)
        return path

    def sync(self, repair=True, online=True):
        return dict(
            art.check_covers(
                self.local,
                self.settings,
                None,
                lambda: False,
                {},
                repair=repair,
                online=online,
                names=self.names,
            )
        )

    def test_from_aurora_without_local_games(self):
        missing = self.add(1)
        damaged = self.add(2, art.HEADER + b"short", "415608CC")
        empty = self.add(3, art.EMPTY, "415608CD")
        stream = BytesIO()
        Image.new("RGB", (900, 600), "blue").save(stream, format="PNG")
        with (
            patch("store_art.candidates", return_value=["mock"]) as candidates,
            patch("store_art.fetch", return_value=stream.getvalue()),
        ):
            self.assertEqual(self.sync(False)["415608CC"], "Неполная обложка")
            candidates.assert_not_called()
            self.assertFalse(missing.exists())
            self.assertEqual(self.names[self.title], "Game " + self.title)
            self.assertEqual(list(self.sync().values()), ["Передана на Xbox"] * 3)
            self.assertEqual(list(self.sync().values()), ["Уже есть на Xbox"] * 3)
            self.assertEqual(candidates.call_count, 3)
        for path in (missing, damaged, empty):
            self.assertEqual(len(art.read_asset(path)), 657408)
        backups = list((self.local / "cover-backups").rglob("*.asset"))
        self.assertCountEqual(
            [p.read_bytes() for p in backups], [art.EMPTY, art.HEADER + b"short"]
        )

    def test_custom_duplicate_and_offline(self):
        custom = self.add(1, b"custom")
        self.add(2, title="415608CC")
        self.add(3, title="415608CC")
        self.add(4, title="FFFE07D1")
        self.add(5, title="415608CD")
        with patch("store_art.candidates") as online:
            result = self.sync(online=False)
            online.assert_not_called()
        self.assertEqual(
            result,
            {
                self.title: "Другой формат · пропущено",
                "415608CC": "Несколько записей",
                "415608CD": "Сеть отключена",
            },
        )
        self.assertEqual(custom.read_bytes(), b"custom")

    def test_rename_failure_restores_original(self):
        path = self.add(1, art.EMPTY)
        original = ftplib.FTP.rename

        def fail(ftp, source, target):
            if source.endswith(".tmp"):
                raise ftplib.error_perm("550 denied")
            return original(ftp, source, target)

        with (
            patch("store_art.prepare", return_value="Готова"),
            patch("store_art.read_asset", return_value=b"replacement"),
            patch.object(ftplib.FTP, "rename", fail),
        ):
            self.assertEqual(self.sync()[self.title], "Файл не прочитан")
        self.assertEqual(path.read_bytes(), art.EMPTY)
        self.assertFalse(list(path.parent.glob("xm-*")))

    def test_concurrent_edit(self):
        path = self.add(1, b"")

        def changed(*args):
            path.write_bytes(b"custom")
            return "Готова"

        with (
            patch("store_art.prepare", side_effect=changed),
            patch("store_art.read_asset", return_value=b"replacement"),
        ):
            self.assertEqual(self.sync()[self.title], "Обложка изменилась")
        self.assertEqual(path.read_bytes(), b"custom")

    def test_empty_pixels_and_truncated_header(self):
        self.assertEqual(art.cover_state(art.HEADER[:150]), "Неполная обложка")
        padded = art.HEADER + bytes(655359) + b"x"
        self.assertEqual(art.cover_state(padded), "Неполная обложка")

    def test_incomplete_ftp_read_is_not_damage(self):
        path = self.add(1, art.HEADER + b"short")
        original = ftplib.FTP.retrbinary

        def short(ftp, cmd, callback, *args):
            if cmd.startswith("RETR GC"):
                return original(ftp, cmd, lambda b: callback(b[:-1]), *args)
            return original(ftp, cmd, callback, *args)

        with (
            patch.object(ftplib.FTP, "retrbinary", short),
            patch("store_art.prepare") as prepare,
        ):
            self.assertEqual(self.sync()[self.title], "Файл не прочитан")
            prepare.assert_not_called()
        self.assertEqual(path.read_bytes(), art.HEADER + b"short")
