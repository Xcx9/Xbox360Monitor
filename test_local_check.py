"""External store verification against synthetic, local torrent manifests only."""

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import libtorrent as lt

from local_check import Checks, ManifestIndex, find_manifest, verify
from store import Part, scan
from store_ui import Scan
from test_store import make_game
from usb_install import plan


def fixture(root):
    folder = root / "Example"
    header, part = make_game(folder)
    # A complete sparse file, whose expected payload is all zeroes.
    with part.open("wb") as stream:
        stream.truncate(768000)
    os.utime(part, (100, 100))
    storage = lt.file_storage()
    lt.add_files(storage, str(folder))
    torrent = lt.create_torrent(storage, 32768, lt.create_torrent.v1_only)
    lt.set_piece_hashes(torrent, str(root))
    path = root / "source.torrent"
    path.write_bytes(lt.bencode(torrent.generate()))
    return header, part, path


class LocalChecks(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.header, self.part, self.path = fixture(self.root)
        self.data = self.root / "state"
        self.game = scan([self.root])[0][0]
        self.manifest = find_manifest(self.game, self.path)

    def check(self, game):
        return verify(game, self.manifest, Checks(self.data))

    def test_sparse_and_cross_file_pieces(self):
        with patch.object(Part, "settled", return_value=False):
            self.assertFalse(self.game.ready_to_serve())
            self.assertEqual(self.check(self.game)[0], 0)
            task = Scan([self.root], data=self.data)
            task.run()
            self.assertEqual(task.ready, [self.game])
            self.assertEqual(
                len(plan(self.header.parents[1], checks=Checks(self.data))[0]), 1
            )
        self.assertNotIn(str(self.root), Checks(self.data).path.read_text())
        self.assertEqual(Checks(self.data).status(self.game)[0], "Проверено")

    def test_wrong_data_and_recovery(self):
        with self.part.open("r+b") as f:
            f.seek(42000)
            f.write(b"wrong")
        # Explicit timestamps keep rapid same-size writes distinct on Windows.
        os.utime(self.part, (104, 104))
        game = scan([self.root])[0][0]
        self.assertEqual(self.check(game)[0], 1)
        with self.assertRaisesRegex(ValueError, "Data0000"):
            plan(game, checks=Checks(self.data))
        self.assertFalse(plan(self.root / "Example", checks=Checks(self.data))[0])
        with self.part.open("r+b") as f:
            f.seek(42000)
            f.write(bytes(5))
        os.utime(self.part, (108, 108))
        game = scan([self.root])[0][0]
        self.assertEqual(Checks(self.data).status(game)[0], "Повторить")
        self.assertEqual(self.check(game)[0], 0)
        self.assertEqual(Checks(self.data).status(game)[0], "Проверено")

    def test_change_or_cancel_does_not_validate(self):
        with self.assertRaises(InterruptedError):
            verify(self.game, self.manifest, Checks(self.data), cancelled=lambda: True)
        self.assertFalse(Checks(self.data).path.exists())

        def change(*args):
            os.utime(self.part, (102, 102))

        with self.assertRaises(ValueError):
            verify(self.game, self.manifest, Checks(self.data), progress=change)
        self.assertFalse(Checks(self.data).path.exists())

    def test_client_index_handles_missing_invalid_and_new_torrents(self):
        client = self.root / "uTorrent"
        client.mkdir()
        source = client / "random-name.torrent"
        self.path.rename(source)
        (client / "broken.torrent").write_bytes(b"bad")
        index = ManifestIndex()
        with patch("local_check.locations", return_value=[client]):

            def lookup():
                return index.lookup(self.game, [], {}, lambda: False)

            self.assertEqual(lookup(), source)
            source.unlink()
            self.assertIsNone(lookup())
            source.write_bytes(b"bad")
            self.assertIsNone(lookup())

    def test_no_matching_metadata(self):
        self.assertIsNone(find_manifest(self.game, self.root / "missing.torrent"))
        self.header.rename(self.header.with_name("A" * 20))
        self.part.parent.rename(self.part.parent.with_name("A" * 20 + ".data"))
        game = scan([self.root])[0][0]
        self.assertIsNone(find_manifest(game, self.path))
