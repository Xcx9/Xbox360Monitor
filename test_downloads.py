"""Private in-process test peer, no tracker, DHT or external connection."""

import tempfile
import time
import unittest
from pathlib import Path

import libtorrent as lt

from downloads import SESSION, Downloads
from store import scan
from test_store import make_game

LOCAL = {
    "enable_dht": False,
    "listen_interfaces": "127.0.0.1:0",
    "outgoing_interfaces": "127.0.0.1",
}


def torrent(root):
    make_game(root / "Example")
    (root / "Example" / "extra.iso").write_bytes(b"x" * 100000)
    storage = lt.file_storage()
    lt.add_files(storage, str(root / "Example"))
    meta = lt.create_torrent(storage, 32768, lt.create_torrent.v1_only)
    lt.set_piece_hashes(meta, str(root))
    return lt.bencode(meta.generate())


class DownloadTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.dest = self.root / "downloads"
        self.dest.mkdir()
        self.raw = torrent(self.root)
        self.jobs = Downloads(self.root / "queue", LOCAL)
        self.addCleanup(self.jobs.close)

    def test_select(self):
        task = self.jobs.parse(self.raw, self.dest)
        opts = task.options()
        self.assertEqual(len(opts), 1)
        self.assertEqual(opts[0].size, 813056)
        with self.assertRaises(ValueError):
            self.jobs.add(task, [])
        with self.assertRaises((ValueError, RuntimeError)):
            self.jobs.parse(b"wrong file", self.dest)
        self.assertIsNone(self.jobs.session)

    def seed(self):
        self.seed_session = lt.session(SESSION | LOCAL)
        params = lt.add_torrent_params()
        params.save_path = str(self.root)
        params.ti = lt.torrent_info(self.raw)
        params.flags &= ~(lt.torrent_flags.auto_managed | lt.torrent_flags.paused)
        self.seed_handle = self.seed_session.add_torrent(params)
        self.addCleanup(self.stop_seeding)
        self.wait(lambda: self.seed_handle.status().is_seeding)
        return ("127.0.0.1", self.seed_session.listen_port())

    def stop_seeding(self):
        # Windows won't remove the temporary folder while the peer holds it open.
        self.seed_session.remove_torrent(self.seed_handle)
        self.seed_handle = self.seed_session = None

    def wait(self, condition):
        end = time.monotonic() + 12
        while not condition() and time.monotonic() < end:
            time.sleep(0.06)
            self.jobs.poll()
        self.assertTrue(
            condition(), [(t.state, t.done, t.total) for t in self.jobs.tasks.values()]
        )

    def test_local_download(self):
        peer = self.seed()
        t = self.jobs.parse(self.raw, self.dest)
        self.jobs.add(t, [t.options()[0].path])
        self.jobs.pause(t)
        self.assertTrue(t.paused)
        self.assertFalse(t.games())
        self.jobs.start(t)
        t.handle.connect_peer(peer)
        self.wait(lambda: t.handle is None)
        self.assertTrue(t.verified, t.state)
        self.assertFalse(scan([self.dest])[0])
        self.assertFalse((t.folder / "Example/extra.iso").exists())
        restored = Downloads(self.root / "queue", LOCAL).tasks[t.key]
        self.assertEqual(restored.games()[0].size, 813056)
        part = t.games()[0].parts[0].path
        part.write_bytes(b"bad")
        with self.assertRaises(ValueError):
            restored.games()
        self.jobs.start(t)
        self.assertFalse(t.games())
        t.handle.connect_peer(peer)
        self.wait(lambda: t.handle is None)
        self.assertTrue(t.verified, t.state)
        self.assertEqual(part.read_bytes(), bytes(range(256)) * 3000)
        self.jobs.forget(t)
        self.assertTrue(part.exists())

    def test_magnet_only_metadata(self):
        peer = self.seed()
        t = self.jobs.parse(
            lt.make_magnet_uri(lt.torrent_info(self.raw)).encode(), self.dest
        )
        self.jobs.add(t, [])
        t.handle.connect_peer(peer)
        self.wait(lambda: t.handle is None)
        self.assertFalse(t.magnet, t.state)
        self.assertEqual(t.options()[0].title, "415608CB")
        self.assertFalse(list(t.folder.rglob("Data0000")))
        self.assertFalse(t.verified)
        self.jobs.add(t, [t.options()[0].path])
        self.jobs.pause(t)
        self.jobs.close()
        queue = Downloads(self.root / "queue", LOCAL)
        self.addCleanup(queue.close)
        task = queue.tasks[t.key]
        self.assertIsNone(queue.session)
        self.assertEqual(task.state, "Пауза")
        self.assertEqual(task.selected, t.selected)
        self.assertIsNone(task.handle)
        with self.assertRaises(ValueError):
            queue.parse(self.raw, self.dest)

    def test_selected_dlc_reaches_usb_plan_after_restart(self):
        from test_usb import TITLE, make_extra
        from usb_install import plan

        make_extra(self.root / "Example" / TITLE / "00000002" / "Bonus")
        files = lt.file_storage()
        lt.add_files(files, str(self.root / "Example"))
        meta = lt.create_torrent(files, 32768, lt.create_torrent.v1_only)
        lt.set_piece_hashes(meta, str(self.root))
        self.raw = lt.bencode(meta.generate())
        peer = self.seed()
        task = self.jobs.parse(self.raw, self.dest)
        self.jobs.add(task, [task.options()[0].path], with_extras=True)
        task.handle.connect_peer(peer)
        self.wait(lambda: task.handle is None)
        self.assertTrue(task.verified, task.state)
        restored = Downloads(self.root / "queue", LOCAL).tasks[task.key]
        self.assertTrue(restored.with_extras)
        game = restored.games()[0]
        groups, warnings = plan(game, restored.extra_paths(game.parts[-1].path))
        self.assertFalse(warnings)
        self.assertEqual([g.kind for g in groups], ["Игра GOD", "DLC"])
