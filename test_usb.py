"""No removable media are used. Simulate a mount inside a private directory."""

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import libtorrent as lt

import usb_install as usb
from downloads import choices, selection
from store import scan
from test_store import make_game

TITLE = "415608CB"
MEDIA = "274AAC23"


def make_extra(path, kind=2, title=TITLE, media=MEDIA):
    path.parent.mkdir(parents=True, exist_ok=True)
    data = bytearray(8192)
    data[:4] = b"LIVE"
    data[0x340:0x344] = (4096).to_bytes(4)
    data[0x344:0x348] = kind.to_bytes(4)
    data[0x34C:0x354] = (4096).to_bytes(8)
    data[0x354:0x358] = bytes.fromhex(media)
    data[0x360:0x364] = bytes.fromhex(title)
    path.write_bytes(data)
    os.utime(path, (100, 100))
    return path


def fake_volume(root):
    (root / usb.GAMES).mkdir(parents=True)
    return usb.Volume(root, root.stat().st_dev, "0123-4567", "Test USB")


class UsbInstallTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.source = self.root / "Example"
        self.header, self.part = make_game(self.source)
        data = bytearray(self.header.read_bytes())
        data[0x354:0x358] = bytes.fromhex(MEDIA)
        self.header.write_bytes(data)
        os.utime(self.header, (100, 100))
        self.game = scan([self.source])[0][0]
        self.dlc = make_extra(self.source / TITLE / "00000002" / "Bonus RUS")
        self.tu = make_extra(
            self.source / TITLE / "000B0000" / "tu0000000e_00000000", 0xB0000
        )
        self.volume = fake_volume(self.root / "usb")
        self.enterContext(patch("usb_install.volumes", return_value=[self.volume]))
        self.enterContext(patch.object(usb.Volume, "check", return_value=None))

    def test_header_routing_copy_and_repeat(self):
        groups, warnings = usb.plan(self.game)
        self.assertFalse(warnings)
        self.assertEqual(len(groups), 3)
        new, old, covers = usb.install(self.volume, groups)
        self.assertEqual((new, old), (4, 0))
        self.assertIn(self.game.key, covers)
        for group in groups:
            for entry in group.files:
                self.assertEqual(
                    (self.volume.root / entry.target).read_bytes(),
                    entry.part.path.read_bytes(),
                )
        self.assertTrue(
            (
                self.volume.root / usb.CONTENT / TITLE / "00000002" / self.dlc.name
            ).exists()
        )
        self.assertTrue(
            (
                self.volume.root / usb.CONTENT / TITLE / "000B0000" / self.tu.name
            ).exists()
        )
        self.assertTrue(
            (
                self.volume.root / usb.GAMES / TITLE / "00007000" / self.game.container
            ).exists()
        )
        self.assertEqual(usb.install(self.volume, groups)[:2], (0, 4))
        self.assertFalse(list(self.volume.root.rglob("*.tmp")))

    def test_existing_conflict_prevents_any_copy(self):
        groups, _ = usb.plan(self.game)
        path = self.volume.root / usb.CONTENT / TITLE / "00000002" / self.dlc.name
        path.parent.mkdir(parents=True)
        for raw in (b"partial", b"X" * 8192):
            path.write_bytes(raw)
            with self.assertRaises(ValueError):
                usb.install(self.volume, groups)
            self.assertEqual(path.read_bytes(), raw)
            self.assertFalse((self.volume.root / usb.GAMES / TITLE).exists())

    def test_stfs_free_blocks_cross_hash_table_boundary(self):
        # 170 occupied data blocks need one table. The next (free) block
        # requires another leaf table and a parent. Preserve all three.
        data = bytearray(self.dlc.read_bytes()[:4096])
        data[0x34C:0x354] = (171 * 4096).to_bytes(8)
        data[0x379:0x37C] = bytes((0x24, 0, 1))
        data[0x395:0x399] = (171).to_bytes(4)
        data[0x399:0x39D] = (1).to_bytes(4)
        caption = "Bonus pack".encode("utf-16-be")
        data[0x411 : 0x411 + len(caption)] = caption
        data.extend(b"X" * (174 * 4096))

        def prepare(raw):
            self.dlc.write_bytes(raw)
            os.utime(self.dlc, (100, 100))
            return usb.plan(self.game)

        groups, warnings = prepare(data)
        self.assertFalse(warnings)
        (dlc,) = (g for g in groups if g.kind == "DLC")
        self.assertEqual(dlc.caption, "Bonus pack")
        self.assertEqual(dlc.size, len(data))
        self.assertEqual(usb.install(self.volume, [dlc])[:2], (1, 0))
        self.assertEqual((self.volume.root / dlc.files[0].target).read_bytes(), data)
        for bad in (data[:-1], data[: -3 * 4096], data + bytes(4096)):
            groups, warnings = prepare(bad)
            self.assertFalse(any(g.kind == "DLC" for g in groups))
            self.assertIn("размер", warnings[0])
        data[0x399:0x39D] = (171).to_bytes(4)
        self.assertIn("свободных блоков", prepare(data)[1][0])
        data[0x399:0x39D] = (2).to_bytes(4)
        self.assertIn("разметкой STFS", prepare(data)[1][0])

    def test_stfs_layout_sizes(self):
        for blocks, tables in (
            (1, 1),
            (170, 1),
            (171, 3),
            (28900, 171),
            (28901, 174),
            (439945, 2605),
            (439994, 2606),
        ):
            for copies in (1, 2):
                self.assertEqual(
                    usb.stfs_size(blocks, copies), (blocks + copies * tables) * 4096
                )

    def test_cancel_during_copy_and_retry(self):
        groups, _ = usb.plan(self.game)
        progress = []
        with self.assertRaises(InterruptedError):
            usb.install(
                self.volume,
                groups,
                lambda *p: progress.append(p),
                lambda: bool(progress),
            )
        self.assertFalse(list(self.volume.root.rglob("*.tmp")))
        self.assertFalse(list(self.volume.root.rglob(self.game.container)))
        self.assertEqual(usb.install(self.volume, groups)[:2], (4, 0))

    def test_legacy_mismatched_truncated_and_other_title(self):
        make_extra(self.source / "Title Update" / "TU_11561V3_0000024000000", 0xB0000)
        make_extra(self.tu.with_name("tu00000002_00000000"), 0xB0000, media="12345678")
        make_extra(self.tu.with_name("other"), 2, title="12345678")
        short = make_extra(self.tu.with_name("partial"))
        short.write_bytes(short.read_bytes()[:-1])
        make_extra(self.tu.with_name("save"), 1)
        make_extra(self.tu.with_name("system"), 2, title="FFFE07D1")
        groups, w = usb.plan(self.game)
        self.assertEqual(len(groups), 3)
        self.assertEqual(len(w), 6)
        self.assertIn("Hdd1/Cache", " ".join(w))
        self.assertIn("Media ID", " ".join(w))

    def test_folder_xbla_dlc_without_folder_names(self):
        other = self.root / "Misc"
        make_extra(other / "bonus")
        make_extra(other / "arcade", 0xD0000)
        groups, _ = usb.plan(other)
        self.assertEqual(
            {g.files[-1].target.parent.name for g in groups}, {"000D0000", "00000002"}
        )

    def test_wrong_device_symlink_and_low_space(self):
        groups, _ = usb.plan(self.game)
        with (
            patch("usb_install.volumes", return_value=[]),
            self.assertRaises(ValueError),
        ):
            usb.install(self.volume, groups)
        with (
            patch("usb_install.disk_space", return_value=(4096, 0)),
            self.assertRaisesRegex(ValueError, "места"),
        ):
            usb.inspect(self.volume, groups)
        (self.volume.root / usb.GAMES / TITLE).symlink_to(
            self.source / TITLE, target_is_directory=True
        )
        with self.assertRaisesRegex(ValueError, "Ссылка"):
            usb.install(self.volume, groups)

    def test_atomic_no_replace(self):
        if os.name == "nt":
            fd = self.root
        else:
            fd = os.open(self.root, os.O_DIRECTORY)
            self.addCleanup(os.close, fd)
        (self.root / "tmp").write_bytes(b"new")
        (self.root / "target").write_bytes(b"old")
        with self.assertRaises(FileExistsError):
            usb.publish(fd, "tmp", "target")
        self.assertEqual((self.root / "target").read_bytes(), b"old")

    def test_update_only_matches_installed_media(self):
        updates, skipped = usb.plan(self.tu.parent)
        self.assertFalse(skipped)
        with self.assertRaisesRegex(ValueError, "Media ID"):
            usb.inspect(self.volume, updates)
        usb.install(self.volume, [usb.game_group(self.game)])
        self.assertEqual(usb.install(self.volume, updates)[:2], (1, 0))

    def test_rus_container_and_torrent_selection(self):
        name = "ABCDEF012345678RUS1C"
        self.header.rename(self.header.with_name(name))
        self.part.parent.rename(self.header.parent / (name + ".data"))
        game = scan([self.source])[0][0]
        self.assertFalse(game.network_compatible)
        self.assertEqual(len(usb.plan(game)[0]), 3)
        storage = lt.file_storage()
        lt.add_files(storage, str(self.source))
        meta = lt.create_torrent(storage, 32768, lt.create_torrent.v1_only)
        lt.set_piece_hashes(meta, str(self.root))
        opts = choices(lt.torrent_info(lt.bencode(meta.generate())))
        self.assertEqual(len(opts), 1)
        for extras, num, total in [(False, 2, game.size), (True, 4, game.size + 16384)]:
            indices, amount = selection(opts, [opts[0].path], extras)
            self.assertEqual((len(indices), amount), (num, total))
