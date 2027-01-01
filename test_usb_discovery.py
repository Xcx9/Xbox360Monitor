"""Simulate Windows enumeration without touching any physical USB drives."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import usb_install as usb
from store import package
from test_store import make_game
from usb_install import volumes


class WindowsDiscoveryTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.disk = self.root / "disk"
        self.disk.mkdir()

    def discover(self, serial="ABCDEF01"):
        row = (self.disk, self.disk.stat().st_dev, serial, "Test USB")
        with (
            patch("usb_install.os") as platform,
            patch("win_usb.disks", return_value=[row]),
        ):
            platform.name = "nt"
            return volumes()

    def test_blank_target_and_first_install(self):
        (volume,) = self.discover()
        self.assertFalse(volume.prepared)
        self.assertEqual(list(self.disk.iterdir()), [])
        header, _ = make_game(self.root / "source")
        game = usb.game_group(package(header))
        with (
            patch.object(usb.Volume, "check"),
            patch("usb_install.volumes", side_effect=self.discover),
        ):
            self.assertEqual(usb.install(volume, [game])[:2], (2, 0))
            self.assertEqual(usb.install(volume, [game])[:2], (0, 2))
        for entry in game.files:
            self.assertEqual(
                (self.disk / entry.target).read_bytes(), entry.part.path.read_bytes()
            )
        self.assertTrue(self.discover()[0].prepared)

    def test_games_only_and_changed_disk(self):
        (self.disk / "Games").mkdir()
        (volume,) = self.discover()
        self.assertFalse(volume.prepared)
        with (
            patch("usb_install.volumes", return_value=self.discover("ABCDEF02")),
            self.assertRaises(ValueError),
        ):
            usb.install(volume, [])
        self.assertFalse((self.disk / "Content").exists())

    def test_custom_path_and_repeated_install(self):
        (volume,) = self.discover()
        header, _ = make_game(self.root / "source")
        game = usb.game_group(package(header))
        custom = self.disk / "Games" / "Racing"
        folder = usb.game_directory(volume, str(custom))
        self.assertEqual(folder, usb.game_directory(volume, r"Games\Racing"))
        self.assertIsNone(usb.game_directory(volume, ""))
        with (
            patch.object(usb.Volume, "check"),
            patch("usb_install.volumes", return_value=[volume]),
        ):
            self.assertEqual(usb.install(volume, [game], game_root=folder), (2, 0, {}))
            self.assertEqual(usb.install(volume, [game], game_root=folder), (0, 2, {}))
            dest = custom / game.title / "00007000" / header.name
            self.assertEqual(dest.read_bytes(), header.read_bytes())
            self.assertFalse((self.disk / usb.GAMES).exists())
            dest.write_bytes(b"other")
            with self.assertRaises(ValueError):
                usb.install(volume, [game], game_root=folder)
            self.assertEqual(dest.read_bytes(), b"other")

    def test_reject_outside_and_reserved_paths(self):
        (volume,) = self.discover()
        for folder in (
            str(self.root / "outside"),
            "../outside",
            "Games/../other",
            "XMTrash",
            "Content/E000000000000001",
            "Games/bad*",
        ):
            with self.subTest(folder=folder), self.assertRaises(ValueError):
                usb.game_directory(volume, folder)
        self.assertEqual(list(self.disk.iterdir()), [])

    def test_empty_console_content(self):
        (self.disk / "Content").mkdir()
        (volume,) = self.discover()
        self.assertFalse(volume.prepared)
        self.assertEqual(list((self.disk / "Content").iterdir()), [])

    def test_prepared_target(self):
        (self.disk / usb.CONTENT).mkdir(parents=True)
        self.assertTrue(self.discover()[0].prepared)
