"""Only synthetic packages, loopback FTP, and scripted Nova/XBDM responses."""

import json
import logging
import socket
import sqlite3
import tempfile
import threading
import time
import unittest
from dataclasses import replace
from io import BytesIO
from pathlib import Path
from unittest.mock import patch

from PIL import Image
from pyftpdlib.authorizers import DummyAuthorizer
from pyftpdlib.handlers import FTPHandler
from pyftpdlib.servers import FTPServer

import bridge_client
import console_remote as remote
import storage
from console_scan import PUBLIC, listing, scan, verify
from console_trash import allowed, change, receipts
from store import package
from test_store import make_game
from test_usb import MEDIA, TITLE, make_extra
from test_xex import make_xex

LOCAL = "127.0.0.1"


class ConsoleTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.receipts = self.base / "receipts"
        self.disk = self.base / "server"
        self.content = self.disk / "Hdd1" / "Content"
        self.header, self.data = make_game(self.content / PUBLIC)
        self.profile = self.content / "E0000123456789AB" / TITLE / "00000001" / "Save"
        self.profile.parent.mkdir(parents=True)
        self.profile.write_bytes(b"private")
        auth = DummyAuthorizer()
        auth.add_user("test", "test", str(self.disk), perm="elradfmw")

        class Handler(FTPHandler):
            authorizer = auth

        logging.disable(logging.INFO)
        self.addCleanup(logging.disable, logging.NOTSET)
        server = FTPServer((LOCAL, 0), Handler)
        self.settings = (LOCAL, str(server.socket.getsockname()[1]), "test", "test")
        stop = threading.Event()

        def serve():
            while not stop.is_set():
                server.serve_forever(timeout=0.01, blocking=False, handle_exit=False)

        worker = threading.Thread(target=serve, daemon=True)
        worker.start()
        self.addCleanup(server.close_all)
        self.addCleanup(worker.join, 2)
        self.addCleanup(stop.set)

    def inventory(self):
        return scan(self.settings)[0]

    def move(self, item):
        change(self.settings, self.receipts, "trash", [item])

    def finish(self, action):
        change(self.settings, self.receipts, action, receipts(self.receipts))

    def install_bridge_files(self):
        folder = self.disk / "Hdd1" / "XMBridge"
        folder.mkdir()
        (folder / "request.bin").write_bytes(b"XMQ1" + bytes(16))
        (folder / "status.bin").write_bytes(b"XMR1" + bytes(132))
        return folder

    @staticmethod
    def status_packet(token):
        return (
            bridge_client.HEADER.pack(b"XMR1", token, 3)
            + bridge_client.VOLUME.pack(0, 4096, 2**32 + 3, 10)
            + bridge_client.VOLUME.pack(0, 512, 2**30, 0)
            + bridge_client.VOLUME.pack(0xC0000034, 0, 0, 0)
            + bridge_client.VOLUME.pack(0, 512, 1, 2)
            + token
        )

    def test_bridge_fresh_response_required(self):
        from Xbox360 import connection

        folder = self.install_bridge_files()
        token = bytes(range(16))
        packet = self.status_packet(token)
        self.assertIsNone(bridge_client.decode(packet, bytes(16)))
        self.assertIsNone(bridge_client.decode(packet[:-1] + b"X", token))
        with self.assertRaises(ValueError):
            bridge_client.decode(packet[:-1], token)
        with self.assertRaises(ValueError):
            bridge_client.decode(b"XMR2" + packet[4:], token)
        result = bridge_client.decode(packet, token)
        self.assertEqual(result.capacity("hdd1"), ((2**32 + 3) * 4096, 40960))
        self.assertEqual(result.capacity("Usb0")[1], 0)
        with self.assertRaisesRegex(ValueError, "C0000034"):
            result.capacity("Usb1")
        with self.assertRaisesRegex(ValueError, "Некорректный"):
            result.capacity("Usb2")
        with (
            connection(self.settings) as ftp,
            self.assertRaisesRegex(ValueError, "свежего"),
        ):
            bridge_client.query(ftp, timeout=0)
        self.assertNotEqual((folder / "request.bin").read_bytes()[4:], bytes(16))

    def test_bridge_refuses_unrelated_files(self):
        folder = self.install_bridge_files()
        original = b"personal-file".ljust(20, b"!")
        (folder / "request.bin").write_bytes(original)
        with self.assertRaisesRegex(ValueError, "Запрос не записан"):
            bridge_client.probe(self.settings)
        self.assertEqual((folder / "request.bin").read_bytes(), original)
        with patch("bridge_client.probe", side_effect=AssertionError):
            disks, _ = storage.inventory(self.settings)
            self.assertIsNone(disks["Hdd1"].capacity)
        disks, errors = storage.inventory(self.settings, bridge=True)
        self.assertIsNone(disks["Hdd1"].capacity)
        self.assertTrue(any("XMBridge" in e for e in errors))
        self.assertEqual((folder / "request.bin").read_bytes(), original)

    def test_bridge_loopback_and_recheck(self):
        folder = self.install_bridge_files()
        (self.disk / "Usb0").mkdir()

        def xbox_reply(seconds):
            self.assertEqual(seconds, 0.25)
            request = (folder / "request.bin").read_bytes()
            self.assertEqual(request[:4], b"XMQ1")
            (folder / "status.bin").write_bytes(self.status_packet(request[4:]))

        with (
            patch("bridge_client.time", wraps=time) as timer,
            patch("storage.space", side_effect=AssertionError),
        ):
            timer.sleep.side_effect = xbox_reply
            disks, _ = storage.inventory(self.settings, bridge=True)
            self.assertEqual(disks["Hdd1"].capacity[1], 40960)
            self.assertEqual(disks["Usb0"].provider, "XMBridge")
            previous = (folder / "request.bin").read_bytes()
            with self.assertRaisesRegex(ValueError, "места"):
                storage.transfer(
                    self.settings,
                    self.receipts,
                    disks["Hdd1"].items[0],
                    "Usb0",
                    move=True,
                    bridge=True,
                )
            self.assertNotEqual(previous, (folder / "request.bin").read_bytes())
        self.assertTrue(self.header.exists())
        self.assertFalse(receipts(self.receipts))
        self.assertFalse(list((self.disk / "Usb0").iterdir()))

    def test_drive_inventory_move_and_restore(self):
        (self.disk / "Usb0").mkdir()
        disks, _ = storage.inventory(self.settings)
        disk = disks["Hdd1"]
        self.assertIsNone(disk.capacity)
        self.assertEqual(disk.usage()[storage.SAVES], 7)
        (item,) = disk.items
        self.assertEqual(disk.usage()[storage.GAMES], item.size)
        data = self.data.read_bytes()
        dest = storage.transfer(self.settings, self.receipts, item, "Usb0", move=True)
        self.assertEqual(dest.folder[2], "GAMES_FREEBOT")
        self.assertEqual(
            (
                self.disk.joinpath(*dest.folder) / (item.launch + ".data/Data0000")
            ).read_bytes(),
            data,
        )
        self.assertFalse(self.header.exists())
        disks, _ = storage.inventory(self.settings)
        self.assertEqual(disks["Hdd1"].usage()[storage.TRASH], item.size)
        self.assertEqual(disks["Usb0"].items, [dest])
        self.finish("restore")
        self.assertEqual(self.data.read_bytes(), data)
        self.assertEqual(self.profile.read_bytes(), b"private")

    def test_custom_ftp_destination(self):
        (self.disk / "Usb0").mkdir()
        (item,) = self.inventory()
        for bad in (
            "../Games",
            "Usb1:/Games",
            "XMTrash",
            "Content/E0000123456789AB",
            "Games/bad*",
        ):
            with self.subTest(path=bad), self.assertRaises(ValueError):
                storage.target(item, "Usb0", bad)
        dest = storage.transfer(
            self.settings, self.receipts, item, "Usb0", game_path=r"Usb0:\Games\Racing"
        )
        self.assertEqual(
            dest.folder, ("Usb0", "Games", "Racing", item.title, "00007000")
        )
        self.assertEqual(
            (self.disk.joinpath(*dest.folder) / dest.launch).read_bytes(),
            self.header.read_bytes(),
        )
        self.assertIn(dest.location, [entry.location for entry in self.inventory()])
        with self.assertRaises(ValueError):
            storage.transfer(
                self.settings,
                self.receipts,
                item,
                "Usb0",
                move=True,
                game_path="Games/Racing",
            )
        self.assertTrue(self.header.exists())
        self.assertFalse(receipts(self.receipts))

    def test_copy_from_usb_and_prevent_overwrite(self):
        launch, _ = make_xex(self.disk / "Usb1" / "Games")
        item = next(x for x in self.inventory() if x.kind == "XEX")
        dest = storage.transfer(self.settings, self.receipts, item, "Hdd1")
        self.assertEqual(
            (self.disk.joinpath(*dest.folder) / dest.launch).read_bytes(),
            launch.read_bytes(),
        )
        with self.assertRaisesRegex(ValueError, "занят"):
            storage.transfer(self.settings, self.receipts, item, "Hdd1", move=True)
        self.assertTrue(launch.exists())
        self.assertFalse(receipts(self.receipts))

    def test_drive_capacity_and_guardrails(self):
        (self.disk / "Usb2").mkdir()
        (item,) = self.inventory()
        for d in ("hDD1", "Usb0/..", "Flash"):
            with self.assertRaises(ValueError):
                storage.target(item, d)
        with self.assertRaises(ValueError):
            storage.target(replace(item, issue="broken"), "Usb2")
        with (
            patch("storage.space", return_value=(2**40, 100)),
            self.assertRaisesRegex(ValueError, "места"),
        ):
            storage.transfer(self.settings, self.receipts, item, "Usb2", True, True)
        with patch("storage.space", side_effect=TimeoutError()):
            disks, errors = storage.inventory(self.settings, True)
            self.assertIsNone(disks["Hdd1"].capacity)
            self.assertTrue(any("XBDM" in e for e in errors))
        self.data.write_bytes(b"changed")
        with self.assertRaises(ValueError):
            storage.transfer(self.settings, self.receipts, item, "Usb2", True)
        self.assertTrue(self.header.exists())

    def test_staging_cancel_and_bad_hash(self):
        usb = self.disk / "Usb0"
        usb.mkdir()
        (item,) = self.inventory()

        def cancel():
            if any(usb.rglob(item.launch)):
                raise InterruptedError()

        with self.assertRaises(InterruptedError):
            storage.transfer(
                self.settings, self.receipts, item, "Usb0", True, check=cancel
            )
        self.assertFalse(list((usb / "XMTransfer").iterdir()))
        from ftplib import FTP

        original = FTP.storbinary

        def corrupt(ftp, cmd, stream, *args, **kwargs):
            return original(
                ftp, cmd, BytesIO(bytes(len(stream.read()))), *args, **kwargs
            )

        with (
            patch.object(FTP, "storbinary", corrupt),
            self.assertRaisesRegex(ValueError, "SHA-256"),
        ):
            storage.transfer(self.settings, self.receipts, item, "Usb0", True)
        self.assertFalse(list((usb / "XMTransfer").iterdir()))
        self.assertEqual(self.inventory(), [item])
        self.assertFalse(receipts(self.receipts))

    def test_rejected_god_header_rolls_back(self):
        from ftplib import FTP, error_perm

        usb = self.disk / "Usb0"
        usb.mkdir()
        (item,) = self.inventory()
        original = FTP.rename

        def reject_header(ftp, src, dest):
            if dest.endswith("/" + item.launch):
                self.assertTrue(Path(str(self.disk) + dest + ".data").exists())
                raise error_perm("550 denied")
            return original(ftp, src, dest)

        with patch.object(FTP, "rename", reject_header), self.assertRaises(error_perm):
            storage.transfer(self.settings, self.receipts, item, "Usb0", True)
        self.assertEqual(self.inventory(), [item])
        self.assertFalse(list((usb / "XMTransfer").iterdir()))
        self.assertFalse(receipts(self.receipts))

    def test_drive_extras(self):
        (self.disk / "Usb1").mkdir()
        folder = self.header.parent.parent
        make_extra(folder / "000B0000" / "tu00000001_00000000", 0xB0000)
        make_extra(folder / "00000002" / "Bonus")
        for item in self.inventory():
            if item.kind in ("TU", "DLC"):
                storage.transfer(self.settings, self.receipts, item, "Usb1")
        with patch("storage.space", return_value=(2**33, 2**32)):
            disks, _ = storage.inventory(self.settings, True)
        usb = disks["Usb1"]
        self.assertEqual({i.kind for i in usb.items}, {"TU", "DLC"})
        self.assertTrue(all(i.folder[2] == PUBLIC for i in usb.items))
        self.assertEqual(sum(usb.usage().values()), 2**33)
        self.assertEqual(usb.usage()[storage.FREE], 2**32)

    def test_disk_space_response(self):
        for prefix, suffix in [(b"200- ", b""), (b"202- reply\r\n", b".\r\n")]:
            client, server = socket.socketpair()
            with server, patch("storage.socket.create_connection", return_value=client):
                server.sendall(
                    b"201- hello\r\n"
                    + prefix
                    + b"totalbyteshi=0x70 totalbyteslo=0x0 freetocallerhi=0x2 freetocallerlo=0x10\r\n"
                    + suffix
                )
                self.assertEqual(
                    storage.space(LOCAL, "Hdd1"), (112 << 32, (2 << 32) + 16)
                )
                self.assertEqual(
                    server.recv(128),
                    b'drivefreespace name="Hdd1:' + bytes([92]) + b'"\r\n',
                )

    def test_restore_purge_and_save_isolation(self):
        (item,) = self.inventory()
        self.assertEqual(item.issue, "")
        self.assertEqual(
            item.size, self.header.stat().st_size + self.data.stat().st_size
        )
        self.move(item)
        self.assertFalse(self.header.exists())
        self.assertFalse(self.data.exists())
        self.assertEqual(receipts(self.receipts)[0].item, item)
        self.header.write_bytes(b"new")
        with self.assertRaisesRegex(ValueError, "занят"):
            self.finish("restore")
        self.assertEqual(self.header.read_bytes(), b"new")
        self.header.unlink()
        self.finish("restore")
        self.assertEqual(self.inventory(), [item])
        self.move(item)
        self.finish("purge")
        self.assertEqual(receipts(self.receipts), [])
        self.assertFalse(self.data.exists())
        self.assertEqual(self.profile.read_bytes(), b"private")

    def test_no_generic_delete_or_unrelated_files(self):
        (item,) = self.inventory()
        for folder in (
            ("Flash", *item.folder[1:]),
            (*item.folder[:2], "E0000123456789AB", *item.folder[3:]),
            (*item.folder[:-1], "00000001"),
            ("..",),
        ):
            self.assertFalse(allowed(replace(item, folder=folder)))
        (self.data.parent / "save.bak").write_bytes(b"x")
        with self.assertRaises(ValueError):
            self.move(item)
        self.assertFalse(allowed(self.inventory()[0]))
        self.assertTrue(self.header.exists())

    def test_purge_refuses_changes(self):
        self.move(self.inventory()[0])
        (r,) = receipts(self.receipts)
        extra = self.disk.joinpath(*r.folder) / "new.file"
        extra.write_bytes(b"new")
        with self.assertRaises(ValueError):
            self.finish("purge")
        self.assertTrue(extra.exists())

    def test_interrupted_rename_recoverable(self):
        import ftplib

        original = ftplib.FTP.rename

        def rename(client, src, dst):
            if src.endswith(".data"):
                raise OSError("disconnect")
            return original(client, src, dst)

        with patch.object(ftplib.FTP, "rename", rename), self.assertRaises(OSError):
            self.move(self.inventory()[0])
        self.assertFalse(self.header.exists())
        self.finish("restore")
        self.assertTrue(self.header.exists())
        self.assertTrue(self.data.exists())

    def test_orphaned_and_changed(self):
        raw = self.header.read_bytes()
        self.header.unlink()
        (orphan,) = self.inventory()
        self.assertIn("Нет контейнера", orphan.issue)
        self.header.write_bytes(raw)
        with self.assertRaises(ValueError):
            self.move(orphan)
        self.data.rename(self.data.with_name("Data0001"))
        (partial,) = self.inventory()
        self.assertIn("Data0000", partial.issue)
        self.header.write_bytes(bytes(len(raw)))
        with self.assertRaises(ValueError):
            self.move(partial)

    def test_hash_and_duplicate(self):
        local, _ = make_game(self.base / "local")
        game = package(local)
        make_game(self.disk / "Usb0" / "Content" / "GAMES_FREEBOT")
        a, b = self.inventory()
        self.assertTrue(all("дубликат" in x.note for x in (a, b)))
        self.assertIn("SHA-256", verify(self.settings, a, [game]))
        self.data.write_bytes(bytes(self.data.stat().st_size))
        self.assertIn("Data0000", verify(self.settings, a, [game]))

    def test_tu_and_dlc(self):
        raw = bytearray(self.header.read_bytes())
        raw[0x354:0x358] = bytes.fromhex(MEDIA)
        raw[0x366:0x368] = bytes((1, 2))
        self.header.write_bytes(raw)
        folder = self.header.parent.parent
        tu = folder / "000B0000"
        make_extra(tu / "tu00000001_00000000", 0xB0000)
        make_extra(tu / "tu00000002_00000000", 0xB0000, media="12345678")
        dlc = make_extra(folder / "00000002" / "Bonus")
        dlc.write_bytes(bytes(8192))
        rows = {x.launch: x for x in self.inventory()}
        self.assertIn("диски 2", rows[self.header.name].note)
        self.assertIn("нулями", rows["Bonus"].issue)
        self.assertIn("совпадает", rows["tu00000001_00000000"].note)
        self.assertIn("Другой", rows["tu00000002_00000000"].note)
        self.move(rows["tu00000001_00000000"])
        self.assertTrue((tu / "tu00000002_00000000").exists())
        self.finish("restore")

    def test_xex_and_large_prefix(self):
        launch, data = make_xex(self.disk / "Usb0" / "Games")
        with launch.open("ab") as f:
            f.write(bytes(2**21))
        item = next(x for x in self.inventory() if x.kind == "XEX")
        self.assertEqual(item.title, TITLE)
        self.move(item)
        self.assertFalse(data.exists())
        self.finish("restore")
        self.assertTrue(data.exists())
        (data.parent / "default.xex").write_bytes(b"nested")
        self.assertFalse(allowed(next(x for x in self.inventory() if x.kind == "XEX")))

    def test_catalog_stale_is_advisory(self):
        path = self.disk / "Game/Data/Databases/content.db"
        path.parent.mkdir(parents=True)
        db = sqlite3.connect(path)
        db.execute("CREATE TABLE ContentItems(TitleId,Directory,Executable,TitleName)")
        db.execute(
            "INSERT INTO ContentItems VALUES(?,?,?,?)",
            (int(TITLE, 16), "/Games/game", "default.xex", "Game"),
        )
        db.commit()
        db.close()
        items, errors = scan(self.settings)
        self.assertFalse(errors)
        self.assertEqual(items[-1].kind, "Aurora")
        self.assertFalse(allowed(items[-1]))

    def test_bad_list(self):
        from unittest.mock import Mock

        ftp = Mock()
        for line in (
            "lrwxrwxrwx 1 2 3 5 Mar 03 10:00 link -> /",
            "-rw-rw-rw- 1 2 3 4 Mar 03 10:00 ../x",
            "unknown",
        ):
            ftp.retrlines.side_effect = lambda cmd, add, line=line: add(line)
            with self.assertRaises(ValueError):
                listing(ftp, ("Hdd1",))

    def test_nova_and_launch(self):
        with patch.object(remote, "HTTPConnection") as http:
            reply = http.return_value.getresponse.return_value
            reply.status = 200
            reply.read.side_effect = [
                b'{"token":"demo"}',
                json.dumps({"titleid": "0x415608CB", "tuver": 2}).encode(),
            ]
            self.assertIn("TU 2", remote.running(LOCAL, ("u", "p")))
            self.assertEqual(
                http.return_value.request.call_args.args[-1]["Authorization"],
                "Bearer demo",
            )
        with patch.object(
            remote, "request", side_effect=[{"token": "demo"}, "ok"]
        ) as req:
            self.assertEqual(
                remote.launch(self.settings, self.inventory()[0], ("u", "p")), "ok"
            )
            args = req.call_args.args
            self.assertEqual(args[2]["type"], 2)
            self.assertTrue(args[2]["path"].startswith(r"\Device\Harddisk0\Partition1"))
        buf = BytesIO()
        Image.new("RGB", (8, 8)).save(buf, "BMP")
        with patch.object(
            remote,
            "request",
            side_effect=[{"token": "demo"}, {"filename": "0" * 25}, buf.getvalue()],
        ):
            remote.capture(LOCAL, ("u", "p"), self.base)
        self.assertEqual(len(list(self.base.glob("*.png"))), 1)
        with self.assertRaises(ValueError):
            remote.site(self.settings, "REBOOT\r\nSITE SHUTDOWN")

    def test_repair_requires_verified_matching_source(self):
        from console_repair import repair
        from local_check import Checks, find_manifest
        from local_check import verify as check_local
        from test_local_check import fixture

        local = self.base / "local"
        header, part, manifest = fixture(local)
        game = package(header)
        (item,) = self.inventory()
        plans = {}
        verify(self.settings, item, [game], plans=plans)
        plan = plans[item.location]
        with self.assertRaisesRegex(ValueError, "магазине"):
            repair(self.settings, item, plan, local)
        check_local(game, find_manifest(game, manifest), Checks(local))
        old = self.data.read_bytes()
        repair(self.settings, item, plan, local)
        self.assertEqual(self.data.read_bytes(), part.read_bytes())
        self.assertEqual(next(self.disk.rglob("Data0000.old")).read_bytes(), old)
        self.data.unlink()
        (item,) = self.inventory()
        verify(self.settings, item, [game], plans=plans)
        repair(self.settings, item, plans[item.location], local)
        self.assertEqual(self.data.read_bytes(), part.read_bytes())

    def test_keep_tu_rechecks_before_moving(self):
        folder = self.header.parent.parent / "000B0000"
        first = make_extra(folder / "tu00000001_00000000", 0xB0000)
        second = make_extra(folder / "tu00000002_00000000", 0xB0000)
        items = {x.launch: x for x in self.inventory()}
        selected = [items[first.name]]
        keep = items[second.name]
        second.write_bytes(b"changed")
        with self.assertRaises(ValueError):
            change(self.settings, self.receipts, "trash", selected, keep)
        self.assertTrue(first.exists())
        make_extra(second, 0xB0000)
        change(self.settings, self.receipts, "trash", selected, keep)
        self.assertFalse(first.exists())
        self.assertTrue(second.exists())

    def test_nova_aurora_only(self):
        path = r"\Device\Harddisk0\Partition1\Apps\Aurora\Aurora.xex"
        with patch.object(remote, "request", side_effect=[{"token": "x"}, "ok"]) as req:
            self.assertEqual(remote.home(LOCAL, ("u", "p"), path), "ok")
            self.assertEqual(req.call_args.args[2]["exec"], "Aurora.xex")
            for bad in (
                path.replace("Apps", ".."),
                path.replace("Aurora.xex", "other.xex"),
                None,
            ):
                with self.assertRaises(ValueError):
                    remote.home(LOCAL, ("u", "p"), bad)
            self.assertEqual(req.call_count, 2)

    def test_pad_release_on_rejection(self):
        a, b = socket.socketpair()
        with b, patch.object(remote.socket, "create_connection", return_value=a):
            b.sendall(
                b"201- connected\r\n200- bound\r\n500- rejected\r\n200- released\r\n"
            )
            with self.assertRaises(ValueError):
                remote.tap(LOCAL, "A")
            self.assertIn(b"unbind", b.recv(1024))
