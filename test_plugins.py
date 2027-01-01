import unittest
from contextlib import nullcontext
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import plugins as p


class LocalFTP:
    def __init__(self, base):
        self.base = Path(base)
        self.cwd("/")
        self.fail = self.corrupt = False

    def path(self, path):
        return self.base / path.lstrip("/")

    def cwd(self, path):
        self.folder = self.path(path)
        if not self.folder.is_dir():
            raise FileNotFoundError(path)

    def retrlines(self, cmd, emit):
        for f in self.folder.iterdir():
            kind = "d" if f.is_dir() else "-"
            emit(f"{kind}rwx 1 a a {f.stat().st_size} Jan 1 00:00 {f.name}")

    def mkd(self, path):
        self.path(path).mkdir()

    def rename(self, old, new):
        if self.fail and "XM-new-" in old:
            raise OSError("rename failed")
        self.path(old).rename(self.path(new))

    def storbinary(self, cmd, stream):
        self.path(cmd[5:]).write_bytes(b"bad" if self.corrupt else stream.read())

    def retrbinary(self, cmd, append):
        append(self.path(cmd[5:]).read_bytes())


class PluginTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.ftp = LocalFTP(temp.name)
        self.dest = p.location("/Hdd1/Apps/Aurora")
        self.folder = self.ftp.path(p.absolute(self.dest))
        root = self.ftp.path("/Hdd1/Apps/Aurora")
        root.mkdir(parents=True)
        (root / "Aurora.xex").touch()
        self.files = {"Main.lua": b"scriptVersion = 2", "icon.png": b"icon"}
        for name, result in [
            ("connection", nullcontext(self.ftp)),
            ("bundled", self.files),
        ]:
            mock = patch.object(p, name, return_value=result)
            mock.start()
            self.addCleanup(mock.stop)

    def test_paths_and_missing(self):
        for path in ("/Hdd1/../Apps", "/Hdd1", "/Flash/Aurora", "/Hdd1/a\nb"):
            with self.assertRaises(ValueError):
                p.location(path)
        p.operate(None, self.dest)
        self.assertFalse(self.folder.exists())

    def test_install_update_backup_and_newer(self):
        p.operate(None, self.dest, True)
        self.assertFalse(p.inspect_store(self.ftp, self.dest, self.files)[1])
        main = self.folder / "Main.lua"
        main.write_bytes(b"scriptVersion = 1")
        p.operate(None, self.dest, True)
        old = next(self.folder.parents[2].glob("XM-old-*"))
        self.assertEqual((old / "Main.lua").read_bytes(), b"scriptVersion = 1")
        self.assertEqual(main.read_bytes(), self.files["Main.lua"])
        main.write_bytes(b"scriptVersion = 3")
        p.operate(None, self.dest, True)
        self.assertEqual(main.read_bytes(), b"scriptVersion = 3")

    def test_rollback_and_unexpected_files(self):
        self.folder.mkdir(parents=True)
        main = self.folder / "Main.lua"
        main.write_bytes(b"old")
        self.ftp.corrupt = True
        with self.assertRaises(ValueError):
            p.operate(None, self.dest, True)
        self.ftp.corrupt = False
        self.ftp.fail = True
        with self.assertRaises(OSError):
            p.operate(None, self.dest, True)
        self.assertEqual(main.read_bytes(), b"old")
        (self.folder / "custom").touch()
        with self.assertRaises(ValueError):
            p.operate(None, self.dest, True)

    def test_bridge_probe_no_overwrite(self):
        dest = p.bridge_client.FOLDER
        files = {"XMBridge.xex": b"sample", "request.bin": b"x", "status.bin": b"y"}
        p.operate(None, dest, True, files)
        with patch.object(p.bridge_client, "query") as query:
            query.return_value.sequence = 134
            self.assertIn("134", p.operate(None, dest, False, files))
            query.assert_called_once_with(self.ftp)
            p.operate(None, dest, True, {"XMBridge.xex": b"changed"})
            self.assertEqual(
                self.ftp.path("/Hdd1/XMBridge/XMBridge.xex").read_bytes(), b"sample"
            )
        with self.assertRaises(ValueError):
            p.bridge_files(self.ftp.path("/Hdd1/XMBridge/XMBridge.xex"))
