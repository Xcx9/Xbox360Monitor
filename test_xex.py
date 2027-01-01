"""Offline, synthetic XEX folders. No Xbox files or physical volumes required."""

import hashlib
import struct
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import libtorrent as lt

import usb_install as usb
from local_check import Checks, find_manifest, verify
from store import StoreServer, XexPackage, scan
from store_ui import Scan
from test_usb import fake_volume


def make_xex(root):
    folder = root / "Example"
    launch = folder / "default.xex"
    data = folder / "movies" / "intro.bin"
    data.parent.mkdir(parents=True)
    data.write_bytes(b"movie" * 20000)
    raw = bytearray(256)
    raw[:4] = b"XEX2"
    struct.pack_into(">I", raw, 8, len(raw))
    struct.pack_into(">III", raw, 20, 1, 0x40006, 64)
    raw[64:68] = bytes.fromhex("01234567")
    raw[76:80] = bytes.fromhex("415608CB")
    launch.write_bytes(raw)
    storage = lt.file_storage()
    lt.add_files(storage, str(folder))
    torrent = lt.create_torrent(storage, 32768, lt.create_torrent.v1_only)
    lt.set_piece_hashes(torrent, str(root))
    (root / "example.torrent").write_bytes(lt.bencode(torrent.generate()))
    return launch, data


class XexTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.launch, self.data = make_xex(self.root)
        self.checks = Checks(self.root / "state")
        self.game = scan([self.root])[0][0]

    def check(self):
        result = verify(self.game, find_manifest(self.game), self.checks)
        self.assertEqual(result[0], 0)

    def test_usb_only_verified_with_subfolders(self):
        g = self.game
        self.assertIsInstance(g, XexPackage)
        self.assertEqual((g.title_id, g.media), ("415608CB", "01234567"))
        self.assertFalse(g.network_compatible)
        self.assertEqual(g.parts[-1].path, self.launch)
        self.assertEqual(g.size, 100256)
        job = Scan([self.root], data=self.checks.path.parent)
        job.run()
        self.assertFalse(job.ready)
        with self.assertRaisesRegex(ValueError, "Проверить"):
            usb.plan(g, checks=self.checks)
        self.check()
        job.run()
        self.assertEqual(job.ready, [g])
        groups, skipped = usb.plan(g, checks=self.checks)
        self.assertFalse(skipped)
        self.assertEqual(usb.plan(self.launch.parent, checks=self.checks), (groups, []))
        disk = fake_volume(self.root / "disk")
        with (
            patch("usb_install.volumes", return_value=[disk]),
            patch.object(usb.Volume, "check", return_value=None),
        ):
            covers = {g.key: hashlib.sha256(self.launch.read_bytes()).hexdigest()}
            self.assertEqual(usb.install(disk, groups), (2, 0, covers))
            self.assertEqual(usb.install(disk, groups), (0, 2, covers))
            custom = Path("Games/Action")
            self.assertEqual(usb.install(disk, groups, game_root=custom), (2, 0, {}))
            custom_game = disk.root / custom / groups[0].files[-1].target.parent.name
            self.assertEqual(
                (custom_game / "default.xex").read_bytes(), self.launch.read_bytes()
            )
            self.assertEqual(
                (custom_game / "movies/intro.bin").read_bytes(), self.data.read_bytes()
            )
        target = disk.root / usb.GAMES / "Call of Duty Modern Warfare 3 [415608CB]"
        self.assertEqual(
            (target / "default.xex").read_bytes(), self.launch.read_bytes()
        )
        self.assertEqual(
            (target / "movies/intro.bin").read_bytes(), self.data.read_bytes()
        )

    def test_folder_names(self):
        title = self.game.title_id
        for name in (" . ", "N" * 100, 'A:/B*?<>|."'):
            folder = usb.xex_folder(name, title)
            usb.safe_name(folder)
            self.assertTrue(folder.endswith(" [415608CB]"))
        self.assertEqual(usb.xex_folder("Example", title), "Example [415608CB]")

    def test_resume_legacy_folder(self):
        self.check()
        groups, _ = usb.plan(self.game, checks=self.checks)
        disk = fake_volume(self.root / "disk")
        legacy = disk.root / usb.GAMES / self.game.title_id / "XEX"
        (legacy / "movies").mkdir(parents=True)
        (legacy / "movies/intro.bin").write_bytes(self.data.read_bytes())
        with (
            patch("usb_install.volumes", return_value=[disk]),
            patch.object(usb.Volume, "check", return_value=None),
        ):
            covers = {
                self.game.key: hashlib.sha256(self.launch.read_bytes()).hexdigest()
            }
            self.assertEqual(usb.install(disk, groups), (1, 1, covers))
        self.assertTrue((legacy / "default.xex").is_file())
        self.assertFalse((disk.root / groups[0].files[-1].target).exists())

    def test_not_served_on_lan(self):
        server = StoreServer("127.0.0.1", [self.game], port=0)
        self.addCleanup(server.stop)
        server.start()
        self.assertNotIn(self.game.key.encode(), server.catalog[0])
        self.assertFalse(server.catalog[1])

    def test_deleted_or_extra_file_invalidates_check(self):
        self.check()
        self.data.unlink()
        with self.assertRaises(ValueError):
            usb.plan(self.game, checks=self.checks)
        for extra in (False, True):
            if extra:
                self.data.with_name("private.txt").write_text("private")
            game = scan([self.root])[0][0]
            self.assertEqual(self.checks.status(game)[0], "Повторить")
            self.assertIsNone(find_manifest(game))
            self.assertFalse(usb.plan(self.launch.parent, checks=self.checks)[0])

    def test_bad_header_and_unsafe_paths(self):
        raw = self.launch.read_bytes()
        for pos, value in (
            (0, b"NOPE"),
            (28, bytes.fromhex("ffffffff")),
            (76, bytes.fromhex("fffe07d1")),
        ):
            self.launch.write_bytes(raw[:pos] + value + raw[pos + 4 :])
            games, warnings = scan([self.root])
            self.assertFalse(games)
            self.assertTrue(warnings)
        self.launch.write_bytes(raw)
        with self.assertRaises(ValueError):
            usb.check_path(
                fake_volume(self.root / "disk"), usb.GAMES / "415608CB/XEX/../escape"
            )
        self.data.unlink()
        self.data.symlink_to(self.launch)
        self.assertFalse(scan([self.root])[0])
