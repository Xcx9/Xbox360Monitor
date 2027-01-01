"""Run with .venv/bin/python -m unittest -v. Only loopback and temporary files."""

import ftplib
import logging
import os
import socket
import sqlite3
import tempfile
import threading
import time
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile

os.environ["QT_QPA_PLATFORM"] = "offscreen"

from pyftpdlib.authorizers import DummyAuthorizer
from pyftpdlib.handlers import FTPHandler
from pyftpdlib.servers import FTPServer
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import QTabWidget

from aurora_info import launch_settings, versions
from backups import backup, verify
from catalog import load_catalog, parse_catalog, save_catalog
from diagnostics import Diagnostics
from games import GameLog, playtime, summary
from history import History
from monitor import Window, application
from Xbox360 import DEFAULT, explain, load_settings, parse, request
from XboxTemp import Telemetry, decode, identify, metadata

FRAME = bytes.fromhex("07 b6 44 0e 40 0b 3d a2 25 1b").ljust(512, b"\0")
LOCAL = "127.0.0.1"


def game_frame():
    frame = bytearray(FRAME)
    frame[16:36] = b"fifazf.tmp.dll\0junk!".ljust(20, b"\0")
    frame[96:352] = rb"\Device\Package_123\default.xex".ljust(256, b"\0")
    frame[352:361] = bytes.fromhex("454109EE 5C5574F4 55")
    return bytes(frame)


class Protocol(unittest.TestCase):
    def test_aurora_snapshot_filters(self):
        data = b"\n".join(
            [
                b'{"filter":"AuroraSql","message":"Dash version: 3"}',
                b'{"filter":"AuroraApp","message":"**** Dash version: 0.7b Rev1655 ****"}',
                b'{"filter":"AuroraApp","message":"Skin version: 0.7b Rev1622"}',
                b'{"filter":"AuroraApp","message":"Plugin version: 0.7b Rev1622"}',
                b'{"filter":"AuroraApp","message":"Kernel version: 2.0.17559.0"}',
                b'{"filter":"AuroraApp","message":"DashLaunch version: 3.21 Rev605"}',
                b'{"filter":"AuroraApp","message":"unexpected"}',
                b'{"filter":"AuroraApp","message":"Kernel version: 1.0 unexpected"}',
                b'{"filter":"AuroraApp",',
            ]
        )
        self.assertEqual(
            versions(data),
            {
                "dash": "0.7b Rev1655",
                "skin": "0.7b Rev1622",
                "plugin": "0.7b Rev1622",
                "kernel": "2.0.17559.0",
                "dashlaunch": "3.21 Rev605",
            },
        )
        ini = b"[Paths]\ntemptime=99\n[Settings]\n;tempport=1\ntempport = 7030 ; test\nTempTime=10\ntempbcast = FALSE\nother=secret\n"
        self.assertEqual(
            launch_settings(ini),
            {"tempport": "7030", "temptime": "10", "tempbcast": "false"},
        )

    def test_udp_metadata(self):
        info = metadata(game_frame())
        self.assertEqual(
            info,
            Telemetry(
                27,
                "fifazf.tmp.dll",
                r"\Device\Package_123\default.xex",
                "454109EE",
                "5C5574F4",
                0x55,
            ),
        )
        self.assertIn("Беспроводной", info.power_label)
        self.assertEqual(info.title, "FIFA 16")
        for size in (10, 16):
            self.assertEqual(metadata(FRAME[:size]), Telemetry(27))
        for data in (
            FRAME[:9],
            FRAME[:11],
            FRAME[:-1],
            bytes(512),
            FRAME[:9] + b"\xff",
        ):
            self.assertEqual(metadata(data), Telemetry())
        for pct in (0, 100):
            self.assertEqual(metadata(FRAME[:9] + bytes([pct])).fan_target, pct)
        frame = bytearray(FRAME)
        frame[16:21] = b"noxex"
        frame[96:105] = rb"\no\title"
        frame[352:361] = b"\xff" * 9
        self.assertEqual(metadata(frame), Telemetry(27, power_code=255))
        self.assertIn("0xFF", metadata(frame).power_label)

    def test_real_prefix(self):
        values = [68.7109375, 64.0546875, 61.04296875, 37.6328125]
        for size in (9, 10, 16, 512):
            self.assertEqual(decode(FRAME[:size]), values)
        self.assertEqual(decode(FRAME[1:9]), values)

    def test_unknown(self):
        for data in (b"", b"\x07", FRAME[:-1], bytes(512), FRAME + b"x"):
            self.assertEqual(decode(data), [])

    def test_title(self):
        frame = bytearray(FRAME)
        frame[352:356] = bytes.fromhex("454109EE")
        self.assertEqual(identify(frame), ("FIFA 16", "454109EE"))
        frame[16:26] = b"Aurora.exe"
        self.assertEqual(identify(frame)[0], "Aurora")
        frame[16:26] = bytes(10)
        frame[352:356] = bytes.fromhex("12345678")
        path = rb"\Device\Partition1\Games\Racing\default.xex"
        frame[96 : 96 + len(path)] = path
        self.assertEqual(identify(frame), ("Racing", "12345678"))
        self.assertEqual(identify(FRAME[:16]), ("", ""))

    def test_diagnostics(self):
        d = Diagnostics()

        def cpu(t, value):
            return d.observe(t, [value, 60, 55, 40])

        self.assertFalse(cpu(100, 70))
        self.assertIn("+20.0", cpu(105, 90))
        self.assertAlmostEqual(d.rates[0], 240)
        self.assertFalse(cpu(110, 86))
        self.assertFalse(cpu(115, 84))
        self.assertFalse(cpu(120, 85))
        self.assertFalse(cpu(125, 82))
        self.assertIn("≥", cpu(130, 85))
        self.assertFalse(cpu(150, 45))
        self.assertEqual(d.start, 150)
        self.assertIsNone(d.rates[0])
        self.assertIn("датчик", cpu(155, 0))
        self.assertIn("датчик", cpu(180, 255))

    def test_migration(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "old.sqlite3"
            db = sqlite3.connect(path)
            db.executescript("""
              CREATE TABLE samples(ip,ts,cpu,gpu,edram,mobo,packet_size,smc);
              CREATE TABLE incidents(ip,ts);
              INSERT INTO incidents VALUES('local',15);
            """)
            db.executemany(
                "INSERT INTO samples VALUES('local',?,70,60,55,34,512,X'07')",
                [(10,), (15,), (40,)],
            )
            db.commit()
            db.close()
            for _ in range(2):
                history = History(path)
                self.assertEqual(history.events("local"), [(15, "")])
                self.assertEqual(
                    [r[:3] for r in history.sessions("local")],
                    [(40, 40, 1), (10, 15, 2)],
                )
                history.close()

    def test_listing(self):
        rows = parse(
            [
                "total 2",
                "12-20-26 12:00PM <DIR> My Games",
                "-rw-r--r-- 1 user group 120 Feb 10 14:40 My File.txt",
                "..",
            ]
        )
        self.assertEqual(rows, [("My Games", True, ""), ("My File.txt", False, "120")])

    def test_ftp_validation(self):
        for name in ("..", "a\nDELE", "abc/def", "\\x"):
            with self.assertRaises(ValueError):
                request(DEFAULT, (name,))
        with self.assertRaises(ValueError):
            request(("8.8.8.8", *DEFAULT[1:]), ())
        self.assertNotIn("secret", explain(ftplib.error_perm("530 secret")))

    def test_config(self):
        with tempfile.TemporaryDirectory() as d:
            config = Path(d) / "config"
            config.write_text("IP: 127.0.0.1\nPort: 21\nLogin: tester\nPassword: a:b")
            self.assertEqual(load_settings(config), (LOCAL, "21", "tester", "a:b"))
            config.write_text("IP: 127.0.0.1")
            with self.assertRaises(ValueError):
                load_settings(config)


class Integration(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = application()

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        self.path = self.root / "test.sqlite3"
        self.w = Window(self.path, ip=LOCAL, port=0)
        self.addCleanup(self.w.close)
        self.w.show()
        self.app.processEvents()

    def wait_for(self, condition):
        until = time.monotonic() + 5
        while not condition() and time.monotonic() < until:
            self.app.processEvents()
            time.sleep(0.01)
        self.assertTrue(condition())

    def test_udp_settings_are_local(self):
        from console_config import saved_ip, saved_port
        from udp_ui import UdpSetup

        with patch("console_config.data_dir", return_value=self.root):
            dialog = UdpSetup()
            self.assertEqual(dialog.ip.text(), "")
            self.assertEqual(dialog.port.value(), 7030)
            for value in ("not-an-ip", "203.0.113.1"):
                dialog.ip.setText(value)
                dialog.save()
                self.assertIsNone(saved_ip())
            dialog.ip.setText("10.0.0.12")
            dialog.port.setValue(7201)
            dialog.save()
            self.assertEqual((saved_ip(), saved_port()), ("10.0.0.12", 7201))
            reopened = UdpSetup()
            self.assertEqual(reopened.port.value(), 7201)

    def test_udp(self):
        w = self.w
        self.assertFalse(w.udp_error)
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sender:
            sender.sendto(FRAME, (LOCAL, w.sock.localPort()))
            port = sender.getsockname()[1]
        self.wait_for(lambda: w.last is not None)
        self.assertEqual(w.specs.sender.text(), f"{LOCAL}:{port}")
        self.assertEqual(w.temps[0].text(), "68.7 °C")
        self.assertEqual(len(w.chart.rows), 1)
        w.last -= 16
        w.tick()
        self.assertEqual(w.temps[0].text(), "— °C")
        w.accept_packet(LOCAL, FRAME)
        self.assertEqual(len(w.rows), 2)
        self.assertEqual(w.temps[0].text(), "68.7 °C")

    def test_udp_only(self):
        w = Window(self.root / "isolated.sqlite3", port=0, udp_only=True)
        self.assertFalse(w.tabs.isTabEnabled(w.tabs.indexOf(w.store)))
        self.assertTrue(w.remote_button.isHidden())
        self.assertNotIn("Пульт Xbox", [a[0] for a in w.palette_dialog.actions])
        self.assertNotIn(w.tabs.indexOf(w.plugins), w.rail.buttons)
        self.assertFalse(any("GitHub" in a[0] for a in w.palette_dialog.actions))
        self.addCleanup(w.close)
        self.assertFalse(w.covers.online or w.games.online.isEnabled())
        self.assertFalse(hasattr(w.specs, "from_file"))
        for page in (w.files, w.backups, w.themes, w.maintenance, w.storage):
            self.assertFalse(w.tabs.isTabEnabled(w.tabs.indexOf(page)))
        with patch.object(w.backups, "observe") as observe:
            w.accept_packet(w.ip, game_frame(), 1037)
            self.assertFalse(w.covers.pending)
            self.assertEqual(w.specs.media_id.text(), "5C5574F4")
            self.assertEqual(w.specs.module.text(), "fifazf.tmp.dll")
            self.assertEqual(w.specs.path.text(), r"\Device\Package_123\default.xex")
            self.assertEqual(w.fan_target.text(), "27 %")
            self.assertEqual(
                w.history.db.execute(
                    "SELECT source_port,module,media_id,power_code FROM udp_details"
                ).fetchone(),
                (1037, "fifazf.tmp.dll", "5C5574F4", 85),
            )
            w.last -= 16
            w.tick()
            self.assertEqual(w.specs.path.text(), "")
            for field in (
                w.fan_target,
                w.specs.media_id,
                w.specs.sender,
                w.specs.power,
                w.specs.fan,
            ):
                self.assertEqual(field.text(), "—")
            aurora = bytearray(FRAME)
            aurora[16:26] = b"Aurora.exe"
            w.accept_packet(w.ip, bytes(aurora))
            observe.assert_not_called()

    def test_fan_history(self):
        w = self.w
        w.accept_packet(LOCAL, FRAME)
        w.history.db.execute("DELETE FROM udp_details")
        w.accept_packet(LOCAL, FRAME[:9])
        w.chart_selector.setCurrentIndex(1)
        self.assertTrue(w.chart.fan_mode)
        self.assertIn("27 %", w.fan_stats.text())
        w.archive.click()
        self.assertEqual([r[5] for r in w.chart.rows], [27, None])
        self.assertFalse(w.grab().isNull())
        w.chart_selector.setCurrentIndex(0)
        self.assertFalse(w.chart.fan_mode)

    def test_fan_alert(self):
        w = self.w
        frame = FRAME[:9] + bytes([100]) + FRAME[10:]
        for data in (frame, frame, FRAME[:9], frame):
            w.accept_packet(LOCAL, data)
        self.assertEqual(len(w.history.events(LOCAL)), 1)
        self.assertIn("100 %", w.history.events(LOCAL)[0][1])
        self.assertEqual(len(list((self.root / "alerts").glob("*.png"))), 1)
        w.accept_packet(LOCAL, FRAME)
        w.accept_packet(LOCAL, frame)
        self.assertEqual(len(w.history.events(LOCAL)), 2)

    def test_history(self):
        w = self.w
        w.accept_packet("127.0.0.2", FRAME)
        w.accept_packet(LOCAL, FRAME[:8])
        w.accept_packet(LOCAL, bytes(512))
        self.assertFalse(w.rows)
        w.mark_button.click()
        w.accept_packet(LOCAL, FRAME)
        w.archive.click()
        self.assertEqual(len(w.chart.rows), 1)
        w.show_mark(0)
        self.assertFalse(w.live.isChecked())
        self.assertEqual(len(w.chart.marks), 1)
        self.assertEqual(len(w.chart.rows), 1)
        w.accept_packet(LOCAL, FRAME)
        self.assertEqual(len(w.chart.rows), 1)
        w.live.click()
        self.assertEqual(len(w.chart.rows), 2)
        self.assertFalse(w.grab().isNull())
        db = History(self.path)
        self.addCleanup(db.close)
        rows, marks = db.window(LOCAL, 0, time.time())
        self.assertEqual(len(rows), 2)
        self.assertEqual(len(marks), 1)
        self.assertEqual(rows[0][1:], tuple(decode(FRAME)))
        self.assertEqual(db.window("127.0.0.2", 0, time.time()), ([], []))
        self.assertEqual(
            db.db.execute("SELECT smc FROM samples LIMIT 1").fetchone()[0], FRAME[:16]
        )

    def test_alert_and_sessions(self):
        w = self.w
        base = time.time() - 60
        frame = bytearray(FRAME)
        frame[352:356] = bytes.fromhex("454109EE")

        def receive(offset, cpu):
            frame[1:3] = bytes([0, cpu])
            with patch("monitor.time.time", return_value=base + offset):
                w.accept_packet(LOCAL, bytes(frame))

        receive(0, 70)
        receive(5, 95)
        receive(10, 95)
        self.assertEqual(len(w.history.events(LOCAL)), 1)
        self.assertTrue(w.warning.isVisible())
        self.assertEqual(len(list((self.root / "alerts").glob("*.png"))), 1)
        w.warning.click()
        self.assertEqual(w.alerts.view.topLevelItemCount(), 1)
        w.alerts.view.setCurrentItem(w.alerts.view.topLevelItem(0))
        w.alerts.open.click()
        self.assertEqual(w.tabs.currentIndex(), 0)
        self.assertFalse(w.live.isChecked())
        self.assertEqual(len(w.chart.marks), 1)
        receive(40, 65)
        self.assertEqual(w.peaks[0], 65)
        self.assertEqual(len(w.history.sessions(LOCAL)), 2)
        self.assertIn("FIFA 16", w.game.text())
        w.tabs.setCurrentWidget(w.sessions)
        self.assertEqual(w.sessions.view.topLevelItemCount(), 2)
        w.apply_limits(90, 15)
        self.assertEqual(w.history.thresholds(LOCAL), (90, 15))

    def test_specifications(self):
        w = self.w
        w.rail.buttons[w.tabs.indexOf(w.specs)].click()
        self.assertEqual(w.page_title.text(), "Характеристики")
        self.assertEqual(w.specs.packet.text(), "—")
        w.files.fields[0].setText(LOCAL)
        w.files.fields[1].setText("2121")
        self.assertEqual(w.specs.ftp.text(), f"{LOCAL}:2121")
        now = time.time()
        with patch("monitor.time.time", return_value=now):
            w.accept_packet(LOCAL, FRAME)
        self.assertEqual(w.specs.packet.text(), "512 байт")
        self.assertEqual(w.specs.interval.text(), "—")
        with patch("monitor.time.time", return_value=now + 5.2):
            w.accept_packet(LOCAL, FRAME)
        self.assertEqual(w.specs.interval.text(), "5,2 с")
        with patch("monitor.time.time", return_value=now + 21):
            w.tick()
        self.assertEqual(w.specs.interval.text(), "—")
        self.assertEqual(w.specs.packet.text(), "—")
        self.assertIsNone(w.files.worker)

    def test_automatic_verification_queue_and_refresh(self):
        from local_check import verify
        from test_local_check import fixture

        page = self.w.store
        self.w.tabs.setCurrentWidget(page)
        root = self.root.resolve()
        _, part, _ = fixture(root)
        self.assertTrue(page.auto_verify.isChecked())
        with (
            patch("store_ui.verify", wraps=verify) as hashed,
            patch("store_ui.QFileDialog.getOpenFileName") as dialog,
        ):
            page.set_sources([root])
            self.wait_for(lambda: page.ready and not page.worker and not page.auto_job)
            self.assertEqual(page.view.topLevelItem(0).text(5), "Проверено")
            page.watch.timeout.emit()
            self.wait_for(lambda: not page.worker)
            self.assertEqual(hashed.call_count, 1)
            with part.open("r+b") as stream:
                stream.write(b"bad")
            os.utime(part, (120, 120))
            page.watch.timeout.emit()
            self.wait_for(lambda: not page.worker and not page.auto_job)
            self.assertFalse(page.ready)
            self.assertIn("Ошибок", page.view.topLevelItem(0).text(5))
            page.watch.timeout.emit()
            self.wait_for(lambda: not page.worker)
            self.assertEqual(hashed.call_count, 2)
            with part.open("r+b") as stream:
                stream.write(bytes(3))
            os.utime(part, (130, 130))
            page.watch.timeout.emit()
            self.wait_for(lambda: page.ready and not page.worker and not page.auto_job)
            self.assertEqual(hashed.call_count, 3)
            dialog.assert_not_called()

    def test_auto_verification_pause_and_resume(self):
        from threading import Event

        from test_local_check import fixture

        page = self.w.store
        self.w.tabs.setCurrentWidget(page)
        fixture(self.root)
        started = Event()

        def wait_until_cancelled(game, manifest, checks, report, cancelled):
            started.set()
            for _ in range(250):
                if cancelled():
                    raise InterruptedError()
                time.sleep(0.01)
            self.fail("verification did not stop")

        with patch("store_ui.verify", side_effect=wait_until_cancelled):
            page.set_sources([self.root])
            self.wait_for(started.is_set)
            self.assertFalse(page.verify.isEnabled())
            self.assertTrue(page.to_usb.isEnabled())
            page.auto_verify.click()
            self.wait_for(lambda: not page.auto_job and not page.worker)
            self.assertFalse((self.root / "local-checks.json").exists())
            self.assertTrue(page.auto_off.exists())
        page.auto_verify.click()
        self.wait_for(lambda: not page.auto_job and not page.worker and page.ready)
        self.assertEqual(page.view.topLevelItem(0).text(5), "Проверено")

    def test_auto_xex_waits_for_manifest_and_stable_files(self):
        from test_xex import make_xex

        page = self.w.store
        self.w.tabs.setCurrentWidget(page)
        root = self.root.resolve() / "Games"
        header, data = make_xex(root)
        torrent = root / "example.torrent"
        hidden = torrent.with_suffix(".later")
        torrent.rename(hidden)
        with patch("store_ui.QFileDialog.getOpenFileName") as dialog:
            page.set_sources([root])
            self.wait_for(lambda: not page.worker)
            self.assertEqual(page.view.topLevelItem(0).text(5), "Ожидание")
            for path in (header, data):
                os.utime(path, (100, 100))
            page.watch.timeout.emit()
            self.wait_for(lambda: not page.worker)
            self.assertFalse(page.auto_job)
            self.assertEqual(page.view.topLevelItem(0).text(5), "Нужна сверка")
            hidden.rename(torrent)
            page.watch.timeout.emit()
            self.wait_for(lambda: page.ready and not page.worker and not page.auto_job)
            self.assertEqual(page.view.topLevelItem(0).text(5), "Проверено")
            dialog.assert_not_called()

    def test_verify_external_in_store(self):
        from store import Part
        from test_local_check import fixture

        page = self.w.store
        self.w.tabs.setCurrentWidget(page)
        root = self.root.resolve()
        fixture(root)
        page.auto_verify.click()
        self.assertTrue(page.auto_off.exists())
        with patch.object(Part, "settled", return_value=False):
            page.set_sources([root])
            self.wait_for(lambda: not page.worker and not page.art.job)
            self.assertFalse(page.ready)
            self.assertIn("Нужна сверка", page.view.topLevelItem(0).text(5))
            page.verify.click()
            self.wait_for(lambda: not page.worker)
            self.assertEqual(len(page.ready), 1)
            self.assertEqual(page.view.topLevelItem(0).text(5), "Проверено")
            self.assertTrue(page.toggle.isEnabled())

    def test_xex_store_and_usb(self):
        from test_xex import make_xex

        page = self.w.store
        self.w.tabs.setCurrentWidget(page)
        root = self.root.resolve() / "Games"
        make_xex(root)
        page.auto_verify.click()
        page.set_sources([root])
        self.wait_for(lambda: not page.worker and not page.art.job)
        row = page.view.topLevelItem(0)
        self.assertIn("XEX", row.text(0))
        self.assertEqual(row.text(5), "Нужна сверка")
        page.verify.click()
        self.wait_for(lambda: not page.worker)
        self.assertEqual(page.view.topLevelItem(0).text(5), "Проверено")
        self.assertFalse(page.toggle.isEnabled())
        with patch("usb_install.volumes", return_value=[]):
            page.to_usb.click()
            self.wait_for(lambda: not page.usb.worker)
            self.assertEqual(len(page.usb.selected()), 1)
            self.assertEqual(page.usb.selected()[0].kind, "Игра XEX")
            page.usb.close()

    def test_store_page(self):
        from store import StoreServer
        from test_store import make_game

        header, _ = make_game(self.root / "Games")
        w = self.w
        page = w.store
        w.tabs.setCurrentWidget(page)
        page.set_sources([self.root / "Games"])
        self.wait_for(lambda: page.worker is None)
        self.assertEqual(page.view.topLevelItemCount(), 1)
        page.search.setText("does-not-exist")
        self.assertTrue(page.view.filtered_empty)
        self.assertIsNone(page.current_game())
        self.assertFalse(page.verify.isEnabled())
        page.search.setText("415608cb")
        self.assertFalse(page.view.filtered_empty)
        self.assertEqual(page.current_game().title_id, "415608CB")
        self.assertTrue(page.verify.isEnabled())
        page.search.clear()
        with patch(
            "store_ui.StoreServer", side_effect=lambda *args: StoreServer(*args, port=0)
        ):
            page.toggle.click()
            self.assertIsNotNone(page.server)
            self.assertFalse(page.add.isEnabled())
            self.assertFalse(page.remove.isEnabled())
            server = page.server
            header.touch()
            page.watch.timeout.emit()
            self.wait_for(lambda: page.worker is None)
            self.assertIs(page.server, server)
            self.assertFalse(server.catalog[1])
            self.assertFalse(page.art.pending)
            os.utime(header, (100, 100))
            page.watch.timeout.emit()
            self.wait_for(lambda: page.worker is None)
            self.assertTrue(server.catalog[1])
            w.accept_packet(LOCAL, FRAME)
            self.assertEqual(w.temps[0].text(), "68.7 °C")
            page.toggle.click()
            self.assertIsNone(page.server)
        page.remove.click()
        self.assertFalse(page.toggle.isEnabled())
        self.assertTrue(header.is_file())

    def test_download_queue_publication(self):
        from PySide6.QtCore import QTimer

        from download_ui import SelectGames
        from test_downloads import LOCAL as ISOLATED
        from test_downloads import torrent

        page = self.w.store
        self.w.tabs.setCurrentWidget(page)
        dest = self.root / "downloads"
        dest.mkdir()
        page.set_sources([dest])
        self.wait_for(lambda: not page.worker)
        page.download.click()
        window = page.downloads
        self.assertTrue(window.isVisible())
        alternate = self.root / "alternate"
        alternate.mkdir()
        with patch(
            "download_ui.QFileDialog.getExistingDirectory", return_value=str(alternate)
        ):
            window.browse.click()
        self.wait_for(lambda: not page.worker)
        self.assertEqual(Path(window.destination.currentText()), alternate.resolve())
        self.assertIn(alternate.resolve(), page.roots)
        window.destination.setCurrentText(str(dest.resolve()))
        queue = window.queue
        queue.settings.update(ISOLATED)
        source = torrent(self.root)
        task = queue.parse(source, dest)
        task.folder.mkdir()
        (self.root / "Example").rename(task.folder / "Example")
        # A complete-looking but unverified download is still hidden.
        page.watch.timeout.emit()
        self.wait_for(lambda: not page.worker)
        self.assertFalse(page.ready)

        def confirm():
            dialog = self.app.activeModalWidget()
            if isinstance(dialog, SelectGames):
                dialog.start.click()

        QTimer.singleShot(30, confirm)
        window.timer.setInterval(75)
        window.begin(source)
        self.wait_for(lambda: bool(page.ready) and not page.worker)
        self.assertEqual(len(page.ready), 1)
        self.assertEqual(window.selected().state, "Проверено")
        self.assertEqual(page.ready[0].title_id, "415608CB")
        page.ready[0].parts[0].path.touch()
        page.watch.timeout.emit()
        self.wait_for(lambda: not page.worker)
        self.assertFalse(page.ready)
        window.close()

    def test_usb_window_installs_selected_and_queues_cover(self):
        from test_store import make_game
        from test_usb import TITLE, fake_volume, make_extra
        from usb_install import Volume

        page = self.w.store
        self.w.tabs.setCurrentWidget(page)
        game = self.root / "Example"
        make_game(game)
        make_extra(game / TITLE / "00000002" / "Bonus")
        page.set_sources([game])
        self.wait_for(lambda: not page.worker and not page.art.job)
        drive = fake_volume(self.root / "disk")
        with (
            patch("usb_install.volumes", return_value=[drive]),
            patch.object(Volume, "check", return_value=None),
        ):
            page.to_usb.click()
            dialog = page.usb
            self.wait_for(lambda: not dialog.worker)
            self.assertTrue(dialog.isVisible())
            self.assertEqual(len(dialog.selected()), 2)
            dialog.none.click()
            self.assertFalse(dialog.start.isEnabled())
            dialog.all.click()
            self.assertTrue(dialog.start.isEnabled())
            with patch(
                "usb_ui.QFileDialog.getExistingDirectory",
                return_value=str(drive.root / "Games"),
            ):
                dialog.browse.click()
            self.assertTrue(dialog.start.isEnabled(), dialog.status.text())
            paths = [
                dialog.table.topLevelItem(i).text(2) for i in range(len(dialog.groups))
            ]
            self.assertIn(str(Path("Games") / TITLE / "00007000"), paths)
            self.assertTrue(
                any("00000002" in path and "Content" in path for path in paths)
            )
            dialog.game_path.setText("../outside")
            self.assertFalse(dialog.start.isEnabled())
            dialog.game_path.clear()
            self.assertTrue(dialog.start.isEnabled())
            dialog.start.click()
            self.wait_for(lambda: not dialog.worker and not page.art.job)
            self.assertEqual(dialog.bar.value(), 1000, dialog.status.text())
            self.assertIn(page.ready[0].key, page.art.pending)
            self.assertTrue(
                (
                    drive.root / "Content/0000000000000000" / TITLE / "00000002/Bonus"
                ).is_file()
            )
            dialog.close()

    @patch("theme_ui.Themes.load")
    def test_sidebar(self, _load):
        w = self.w
        for width, compact in [(1216, False), (900, True), (1200, False)]:
            w.resize(width, 720)
            self.app.processEvents()
            self.assertEqual(w.rail.compact, compact)
            for i, button in w.rail.buttons.items():
                button.click()
                self.app.processEvents()
                self.assertEqual(w.tabs.currentIndex(), i)
                self.assertEqual(w.page_title.text(), button.accessibleName())
                self.assertEqual(w.playing.isVisible(), i == 0)
                self.assertTrue(all(t.isVisible() for t in w.temps))
                self.assertTrue(button.isChecked())
            w.tabs.setCurrentIndex(0)
            self.assertTrue(w.rail.buttons[0].isChecked())

    def test_find_plugins_and_latest_release(self):
        from monitor_updates import VERSION

        w = self.w
        dialog = w.palette_dialog
        self.assertIn(VERSION, w.rail.subtitle.text())
        self.assertIn(w.tabs.indexOf(w.plugins), w.rail.buttons)
        w.open_palette()
        for query in ("Плагины", "plugins", "XMStore", "XMBridge"):
            dialog.search.setText(query)
            self.assertEqual(dialog.entries.currentItem().text(), "Плагины")
        dialog.choose()
        self.assertIs(w.tabs.currentWidget(), w.plugins)
        self.assertIsNone(w.plugins.worker)
        with patch("navigation.QDesktopServices.openUrl") as open_url:
            w.open_palette()
            for query in (
                "Xbox360Monitor",
                "Xbox 360 Monitor",
                "приложение последней версии",
                "последняя версия",
                "latest version",
            ):
                dialog.search.setText(query)
                self.assertIn("GitHub", dialog.entries.currentItem().text())
            open_url.assert_not_called()
            dialog.choose()
            open_url.assert_called_once()
            self.assertEqual(
                open_url.call_args.args[0].toString(),
                "https://github.com/Xcx9/Xbox360Monitor/releases/latest",
            )

    def test_find_actions_and_page_history(self):
        from PySide6.QtCore import Qt
        from PySide6.QtTest import QTest

        w = self.w
        w.rail.find.click()
        self.app.processEvents()
        dialog = w.palette_dialog
        self.assertTrue(dialog.isVisible())
        dialog.search.setText("Корзина")
        self.assertEqual(dialog.entries.currentItem().text(), "Корзина")
        QTest.keyClick(dialog.search, Qt.Key.Key_Return)
        self.app.processEvents()
        self.assertIs(w.tabs.currentWidget(), w.maintenance)
        self.assertTrue(w.maintenance.trash())
        self.assertIsNone(w.maintenance.worker)
        self.assertTrue(w.maintenance.filters.buttons[-1].isChecked())
        self.assertFalse(w.trends[0].isVisible())
        w.maintenance.filters.buttons[2].click()
        self.assertEqual(w.maintenance.filter.currentIndex(), 2)
        w.tabs.setCurrentWidget(w.library)
        w.back.click()
        self.assertIs(w.tabs.currentWidget(), w.maintenance)
        w.back.click()
        self.assertEqual(w.tabs.currentIndex(), 0)
        self.assertTrue(w.trends[0].isVisible())
        self.assertFalse(w.back.isVisible())
        w.open_palette()
        dialog.search.setText("random phrase without matches")
        dialog.choose()
        self.assertTrue(dialog.isVisible())
        dialog.close()

    def test_remote_and_find_shortcuts(self):
        from PySide6.QtCore import Qt
        from PySide6.QtTest import QTest

        w = self.w
        w.activateWindow()
        self.app.processEvents()
        QTest.keyClick(w, Qt.Key.Key_K, Qt.KeyboardModifier.ControlModifier)
        self.app.processEvents()
        self.assertTrue(w.palette_dialog.isVisible())
        search = w.palette_dialog.search
        search.setText("Пульт")
        QTest.keyClick(search, Qt.Key.Key_Return)
        self.app.processEvents()
        remote = w.maintenance.remote
        self.assertTrue(remote.isVisible())
        self.assertFalse(remote.enabled_pad.isChecked())
        remote.enabled_pad.click()
        remote.ftp()
        self.assertFalse(remote.enabled_pad.isChecked())
        self.assertIs(w.tabs.currentWidget(), w.files)
        self.assertIsNone(w.files.worker)
        self.assertEqual(w.tabs.indexOf(w.files), 1)

    def test_dashboard_modes_and_small_window(self):
        w = self.w
        self.assertTrue(w.welcome.isVisible())
        w.accept_packet(LOCAL, FRAME)
        self.assertFalse(w.welcome.isVisible())
        w.chart_modes.buttons[1].click()
        w.periods.buttons[2].click()
        self.assertTrue(w.chart.fan_mode)
        self.assertEqual(w.span.currentData(), 900)
        self.assertTrue(w.chart_modes.buttons[1].isChecked())
        self.assertTrue(w.periods.buttons[2].isChecked())
        w.resize(900, 690)
        w.archive.click()
        self.app.processEvents()
        self.assertTrue(w.span.isVisible())
        self.assertTrue(w.end.isVisible())
        self.assertFalse(w.periods.buttons[0].isVisible())
        w.span.setCurrentIndex(0)
        w.live.click()
        self.assertTrue(w.periods.buttons[0].isChecked())
        self.assertFalse(w.span.isVisible())
        w.manage_game("415608CB")
        self.assertEqual(w.maintenance.search.text(), "415608CB")
        self.assertTrue(w.remote_button.isVisible())
        self.assertIsNone(w.files.worker)

    def test_trends(self):
        w = self.w
        base = time.time()
        for dt in (0, 10, 110, 125):
            with patch("monitor.time.time", return_value=base + dt):
                w.accept_packet(LOCAL, FRAME)
        self.assertEqual(
            [t for t, _ in w.trends[0].points], [base + 10, base + 110, base + 125]
        )
        self.assertFalse(w.grab().isNull())
        with patch("monitor.time.time", return_value=base + 141):
            w.tick()
        self.assertFalse(w.trends[0].points)

    def test_compact_playing_card(self):
        w = self.w
        w.resize(900, 690)
        self.app.processEvents()
        w.accept_packet(LOCAL, game_frame())
        self.assertEqual(w.game.text(), "FIFA 16")
        self.assertLess(w.playing.layout().contentsMargins().right(), 100)

    def test_playing_card(self):
        w = self.w
        self.assertTrue(w.game.isVisible())
        self.assertEqual(w.game.text(), "Ожидание данных")
        frame = bytearray(FRAME)
        frame[352:356] = bytes.fromhex("454109EE")
        w.accept_packet(LOCAL, frame)
        self.assertEqual(w.activity.text(), "Играет в")
        self.assertEqual(w.game.text(), "FIFA 16")
        self.assertEqual(w.game_id.text(), "454109EE")
        frame[16:26] = b"Aurora.exe"
        frame[352:356] = bytes(4)
        w.accept_packet(LOCAL, frame)
        self.assertEqual(w.activity.text(), "Открыто меню")
        self.assertEqual(w.game.text(), "Aurora")
        self.assertEqual(w.game_id.text(), "—")
        w.last -= 16
        w.tick()
        self.assertEqual(w.game.text(), "Нет сигнала")
        self.assertEqual(w.session_time.text(), "—")

    def test_graph(self):
        w = self.w
        w.accept_packet(LOCAL, FRAME)
        before = (w.chart.end + w.chart.start) / 2
        w.zoom(-1, 0.5)
        self.assertAlmostEqual((w.chart.end + w.chart.start) / 2, before, delta=1)
        self.assertEqual(w.span.currentData(), 60)
        self.assertFalse(w.live.isChecked())
        for check in w.series:
            check.click()
        self.assertEqual(sum(w.chart.visible_lines), 1)
        self.assertTrue(w.series[-1].isChecked())
        w.live.click()
        self.assertEqual(len(w.chart.rows), 1)
        self.assertFalse(w.grab().isNull())

    def test_local_cover(self):
        w = self.w
        folder = w.covers.root
        folder.mkdir()
        pix = QPixmap(60, 90)
        pix.fill()
        self.assertTrue(pix.save(str(folder / "454109EE.png")))
        frame = bytearray(FRAME)
        frame[352:356] = bytes.fromhex("454109EE")
        w.accept_packet(LOCAL, bytes(frame))
        self.assertIn("454109EE", w.covers.cache)
        self.assertFalse(w.covers.pending)
        self.assertEqual(w.cover.pixmap().height(), 68)
        self.assertIsNone(w.covers.get("../oops"))
        w.accept_packet(LOCAL, FRAME)
        self.assertEqual(w.cover.pixmap().height(), 48)

    def test_game_runs(self):
        w = self.w
        base = datetime(2026, 1, 1, 23, 59, 58).timestamp()
        for dt, title_id, name in [
            (0, "454109EE", "FIFA 16"),
            (5, "454109EE", "FIFA 16"),
            (10, "", "Aurora"),
            (15, "454109EE", "FIFA 16"),
            (20, "454109EE", "FIFA 16"),
            (25, "4D5307E6", "Halo 3"),
            (30, "4D5307E6", "Halo 3"),
            (50, "4D5307E6", "Halo 3"),
            (55, "FFFE07D1", "Xbox 360 Dashboard"),
        ]:
            w.history.save(
                LOCAL, base + dt, [50 + dt, 50, 45, 40], FRAME, base, name, title_id, ""
            )
        log = GameLog()
        runs = log.read(w.history.db, LOCAL)
        self.assertEqual(len(log.read(w.history.db, LOCAL)), 4)
        self.assertEqual(len(runs), 4)
        self.assertEqual(playtime(runs), 15)
        groups, days = summary(runs)
        self.assertEqual([playtime(group) for group in groups], [10, 5])
        self.assertEqual(list(days.values()), [2, 13])
        w.tabs.setCurrentWidget(w.games)
        self.assertEqual(w.games.table.topLevelItem(0).text(3), "60.0 / 70.0")
        for mode, count in ((1, 4), (2, 2), (0, 2)):
            w.games.mode.setCurrentIndex(mode)
            self.assertEqual(w.games.table.topLevelItemCount(), count)
        w.games.open_row(w.games.table.topLevelItem(0))
        self.assertEqual(w.tabs.currentIndex(), 0)

    def test_cold_starts(self):
        w = self.w
        for start in (1000, 1100):
            for dt in (0, 5, 300, 305):
                w.history.save(
                    LOCAL, start + dt, [55, 51, 48, 37], FRAME, start, "", "", ""
                )
        w.tabs.setCurrentWidget(w.starts)
        self.assertEqual(w.starts.selectors[0].currentData(), 1100)
        self.assertEqual(w.starts.chart.lines[0], [(0, 55), (5, 55), (300, 55)])
        w.starts.sensor.setCurrentIndex(1)
        self.assertEqual(w.starts.chart.lines[1][-1], (300, 51))
        w.starts.sensor.setCurrentIndex(4)
        self.assertEqual(w.starts.chart.lines[1][-1], (300, 27))
        self.assertIn("27.0 %", w.starts.stats[1].text())
        w.starts.flags[1].click()
        self.assertEqual(w.history.cold_starts(LOCAL), {1000})
        w.starts.flags[1].click()
        self.assertFalse(w.history.cold_starts(LOCAL))

    def test_bad_manifest(self):
        path = self.root / "invalid.zip"
        with ZipFile(path, "w") as archive:
            archive.writestr("a", "data")
            archive.writestr("manifest.json", '{"a":"incorrect"}')
        with self.assertRaises(ValueError):
            verify(path)

    def start_ftp(self, writable=False):
        folder = self.root / "ftp" / "My Games"
        folder.mkdir(parents=True)
        (folder / "test.bin").write_bytes(FRAME)
        auth = DummyAuthorizer()
        auth.add_user(
            "tester", "local", str(folder.parent), perm="elrwfdm" if writable else "elr"
        )

        class ReadOnly(FTPHandler):
            authorizer = auth

        logging.disable(logging.INFO)
        self.addCleanup(logging.disable, logging.NOTSET)
        server = FTPServer((LOCAL, 0), ReadOnly)
        port = server.socket.getsockname()[1]
        stop = threading.Event()

        def run_server():
            while not stop.is_set():
                server.serve_forever(timeout=0.02, blocking=False, handle_exit=False)

        thread = threading.Thread(target=run_server, daemon=True)
        thread.start()
        self.addCleanup(server.close_all)
        self.addCleanup(thread.join, 2)
        self.addCleanup(stop.set)
        return folder, (LOCAL, str(port), "tester", "local")

    def test_bridge_controls(self):
        from bridge_client import Snapshot

        w = self.w
        p = w.storage
        w.tabs.setCurrentWidget(p)
        for field, value in zip(w.files.fields, (LOCAL, "21", "test", "test")):
            field.setText(value)
        self.assertTrue(p.ping.isHidden())
        response = Snapshot(5, {"Hdd1": (1000, 100)}, {"Usb0": "Нет диска"})
        with (
            patch("bridge_client.probe", return_value=response) as probe,
            patch.object(w.maintenance, "show_text") as report,
        ):
            p.source.setCurrentIndex(2)
            self.assertFalse(p.ping.isHidden())
            probe.assert_not_called()
            p.ping.click()
            self.assertIs(p.worker, w.files.worker)
            self.wait_for(lambda: p.worker is None)
            self.assertIn("ответ №5", p.status.text())
            self.assertIn("Usb0", report.call_args.args[1])
            probe.assert_called_once()
            p.source.setCurrentIndex(0)
            self.assertTrue(p.ping.isHidden())
            self.assertIsNone(w.files.worker)

    def test_storage_ui(self):
        from PySide6.QtCore import Qt
        from PySide6.QtTest import QTest

        from test_store import make_game

        folder, settings = self.start_ftp(writable=True)
        header, _ = make_game(folder.parent / "Hdd1/Content/0000000000000000")
        (folder.parent / "Usb0").mkdir()
        w = self.w
        for field, value in zip(w.files.fields, settings):
            field.setText(value)
        p = w.storage
        w.tabs.setCurrentWidget(p)
        p.scan_button.click()
        self.assertIs(w.files.worker, p.worker)
        self.wait_for(lambda: not p.worker)
        self.assertEqual(p.table.topLevelItemCount(), 1, p.status.text())
        self.assertIn("неизвестны", p.summary.text())
        self.assertEqual(p.destination.currentText(), "Usb0")
        p.search.setText("absent")
        self.assertEqual(p.table.topLevelItemCount(), 0)
        p.search.clear()
        self.app.processEvents()
        QTest.mouseClick(p.map, Qt.MouseButton.LeftButton, pos=p.map.rect().center())
        p.game_path.setText("../Games")
        self.assertFalse(p.move.isEnabled())
        p.game_path.setText("Games/Racing")
        with patch("storage_ui.confirm", return_value=False) as custom:
            p.copy.click()
            self.assertIn("Games/Racing", custom.call_args.args[2])
        p.game_path.clear()
        self.assertTrue(p.move.isEnabled())
        with patch("storage_ui.confirm", return_value=False) as dialog:
            p.move.click()
            self.assertIn("Проверь вручную", dialog.call_args.args[2])
        self.assertIsNone(p.worker)
        self.assertTrue(header.exists())
        with patch("storage_ui.confirm", return_value=True):
            p.move.click()
        self.assertIsNotNone(w.files.worker)
        self.wait_for(lambda: not p.worker)
        self.assertIn("Исходник в корзине", p.status.text())
        self.assertIsNone(w.files.worker)
        self.assertFalse(header.exists())
        self.assertEqual(p.table.topLevelItemCount(), 0)
        p.drive.setCurrentText("Usb0")
        self.assertEqual(p.table.topLevelItemCount(), 1)
        p.choose("Корзина")
        self.assertIs(w.tabs.currentWidget(), w.maintenance)
        self.assertEqual(w.maintenance.table.topLevelItemCount(), 1)

    def test_console_maintenance_ui(self):
        from test_store import make_game

        folder, settings = self.start_ftp(writable=True)
        header, part = make_game(folder.parent / "Usb0/Content/GAMES_FREEBOT")
        part.write_bytes(b"")
        w = self.w
        for field, value in zip(w.files.fields, settings):
            field.setText(value)
        page = w.maintenance
        w.tabs.setCurrentWidget(page)
        page.scan_button.click()
        self.assertIsNotNone(w.files.worker)
        self.wait_for(lambda: not page.worker)
        self.assertIsNone(w.files.worker)
        page.filter.setCurrentIndex(2)
        self.assertEqual(page.table.topLevelItemCount(), 1, page.status.text())
        page.table.setCurrentItem(page.table.topLevelItem(0))
        self.assertTrue(page.remove.isEnabled())
        self.assertFalse(page.play.isEnabled())
        with patch("console_ui.confirm", return_value=False):
            page.remove.click()
        self.assertIsNone(page.worker)
        self.assertTrue(header.exists())
        with patch("console_ui.confirm", return_value=True):
            page.remove.click()
            self.wait_for(lambda: not page.worker)
            self.assertFalse(header.exists(), page.status.text())
            page.filter.setCurrentIndex(5)
            self.assertEqual(page.table.topLevelItemCount(), 1)
            page.table.setCurrentItem(page.table.topLevelItem(0))
            page.restore.click()
            self.wait_for(lambda: not page.worker)
        self.assertTrue(header.exists(), page.status.text())
        self.assertTrue(part.exists())

    def test_cover_window_reads_without_install_and_restores_result(self):
        from PIL import Image

        from store_art import EMPTY, prepare
        from store_queue import ArtQueue

        folder, settings = self.start_ftp(writable=True)
        data = folder.parent / "Game/Data"
        (data / "Databases").mkdir(parents=True)
        db = sqlite3.connect(data / "Databases/content.db")
        self.addCleanup(db.close)
        db.execute("CREATE TABLE ContentItems(Id INTEGER PRIMARY KEY,TitleId)")
        db.execute("INSERT INTO ContentItems VALUES(55,0x545407D8)")
        db.commit()
        cover = data / "GameData/545407D8_00000037/GC545407D8.asset"
        cover.parent.mkdir(parents=True)
        cover.write_bytes(EMPTY)
        local = self.root / "covers"
        local.mkdir(exist_ok=True)
        Image.new("RGB", (900, 600), "blue").save(local / "545407D8-full.jpg")
        self.assertEqual(prepare(local, "545407D8", False), "Готова")
        art = self.w.store.art
        self.w.files.configured = settings
        self.w.cover_button.click()
        dialog = self.w.cover_window
        self.assertTrue(dialog.isVisible())
        self.assertEqual(dialog.rows["545407D8"].text(0), "BioShock")
        self.assertEqual(dialog.rows["545407D8"].text(3), "Не проверено")
        dialog.verify.click()
        self.wait_for(lambda: not art.check)
        self.assertEqual(cover.read_bytes(), EMPTY)
        self.assertEqual(dialog.rows["545407D8"].text(3), "Пустая обложка")
        dialog.repair.click()
        self.wait_for(lambda: not art.check)
        asset = local / "aurora/545407D8.asset"
        self.assertEqual(cover.read_bytes(), asset.read_bytes(), dialog.message.text())
        self.assertEqual(dialog.rows["545407D8"].text(3), "Передана на Xbox")
        asset.unlink()
        (local / "545407D8-full.jpg").unlink()
        (local / "545407D8.jpg").unlink()
        dialog.verify.click()
        self.wait_for(lambda: not art.check)
        self.assertEqual(dialog.rows["545407D8"].text(3), "Уже есть на Xbox")
        self.assertFalse(art.pending)
        self.assertIsNone(self.w.files.worker)
        restored = ArtQueue(self.root, LOCAL, self.w.library)
        restored.restore()
        self.assertEqual(restored.results, art.results)
        art.prepared["54540861"] = "Готова"
        art.enqueue("54540861_0123456789ABCDEF1234", "a" * 64)
        self.assertEqual(self.w.cover_button.text(), "Обложки · 1")
        self.assertEqual(dialog.rows["54540861"].text(2), "В очереди на Xbox")
        self.assertEqual(dialog.rows["54540861"].text(3), "Не проверено")

    def test_store_delivery_after_scan(self):
        import hashlib
        from http.client import HTTPConnection

        from PIL import Image

        from store import StoreServer
        from store_art import EMPTY, deliver, read_asset
        from store_queue import ArtQueue
        from test_store import make_game

        folder, settings = self.start_ftp(writable=True)
        ftp = folder.parent
        header, part = make_game(self.root / "Library")
        key = "415608CB_" + header.name
        target = ftp / "Usb0/Content/GAMES_FREEBOT/415608CB/00007000"
        target.mkdir(parents=True)
        dbfile = ftp / "Game/Data/Databases/content.db"
        dbfile.parent.mkdir(parents=True)
        db = sqlite3.connect(dbfile)
        self.addCleanup(db.close)
        db.execute(
            "CREATE TABLE ContentItems(Id INTEGER PRIMARY KEY,TitleId,Executable,Directory)"
        )
        db.execute(
            "INSERT INTO ContentItems VALUES(2,0x415608CB,?,?)",
            (header.name, r"\Content\0000000000000000\415608CB\00007000"),
        )
        db.commit()
        remote = ftp / "Game/Data/GameData/415608CB_0000002D"
        (remote / "PluginData").mkdir(parents=True)
        (remote / "GL415608CB.asset").write_bytes(b"logo")
        cover = remote / "GC415608CB.asset"
        cover.write_bytes(EMPTY)
        local = self.root / "covers"
        local.mkdir(exist_ok=True)
        Image.new("RGB", (900, 600), "green").save(local / "415608CB-full.jpg")
        page = self.w.store
        self.w.tabs.setCurrentWidget(page)
        page.set_sources([self.root / "Library"])
        self.wait_for(lambda: page.worker is None and not page.art.job)
        self.assertEqual(page.art.describe(key), "Готова на ПК")
        config = self.root / "credentials"
        config.write_text("IP: {}\nPort: {}\nLogin: {}\nPassword: {}".format(*settings))
        page.art.configure(config)
        self.assertEqual(page.art.config.read_text(), str(config))
        with patch(
            "store_ui.StoreServer", side_effect=lambda *args: StoreServer(*args, port=0)
        ):
            page.switch()

        def get(path):
            conn = HTTPConnection(*page.server.server_address, timeout=3)
            try:
                conn.request("GET", path)
                reply = conn.getresponse()
                self.assertEqual(reply.status, 200)
                return reply.read()
            finally:
                conn.close()

        get(f"/size/{key}/1")
        self.assertEqual(get(f"/file/{key}/0"), part.read_bytes())
        self.app.processEvents()
        self.assertFalse(page.art.pending)
        game = get(f"/file/{key}/1")
        self.wait_for(lambda: key in page.art.pending)
        page.stop()
        queue = ArtQueue(self.root, LOCAL, self.w.library)
        queue.restore()
        self.wait_for(lambda: not queue.job)
        self.assertEqual(queue.status[key], "Жду сканирования Aurora")
        self.assertEqual(cover.read_bytes(), EMPTY)
        db.execute(
            "INSERT INTO ContentItems VALUES(45,0x415608CB,?,?)",
            (header.name.lower(), r"\Content\GAMES_FREEBOT\415608CB\00007000"),
        )
        db.commit()
        installed = target / header.name
        installed.write_bytes(b"wrong")
        queue.refresh([], manual=True)
        self.wait_for(lambda: not queue.job)
        self.assertEqual(queue.status[key], "Жду игру на USB")
        self.assertEqual(cover.read_bytes(), EMPTY)
        installed.write_bytes(game)
        queue.refresh([], manual=True)
        self.wait_for(lambda: not queue.job)
        self.assertEqual(queue.status[key], "Передана на Xbox")
        self.assertEqual(queue.results["415608CB"][1], "Передана на Xbox")
        restored = ArtQueue(self.root, LOCAL, self.w.library)
        restored.restore()
        self.assertEqual(restored.results, queue.results)
        self.assertFalse(queue.pending)
        self.assertFalse(list(queue.outbox.glob("*.sha256")))
        self.assertEqual(
            (
                self.root / "cover-backups" / LOCAL / (remote.name + ".asset")
            ).read_bytes(),
            EMPTY,
        )
        payload = read_asset(local / "aurora" / "415608CB.asset")
        self.assertEqual(cover.read_bytes(), payload)
        digest = hashlib.sha256(game).hexdigest()
        for original in (b"other", b"X" * 2048, payload):
            cover.write_bytes(original)
            self.assertEqual(
                deliver(self.root, settings, key, digest), ("Уже есть на Xbox", True)
            )
            self.assertEqual(cover.read_bytes(), original)
        cover.unlink()
        self.assertEqual(
            deliver(self.root, settings, key, digest), ("Передана на Xbox", True)
        )
        self.assertEqual(cover.read_bytes(), payload)
        self.assertEqual((remote / "GL415608CB.asset").read_bytes(), b"logo")

    def test_game_library(self):
        folder, settings = self.start_ftp()
        dbfile = folder.parent / "Game/Data/Databases/content.db"
        dbfile.parent.mkdir(parents=True)
        db = sqlite3.connect(dbfile)
        db.executescript("""
          CREATE TABLE ContentItems(Id INTEGER PRIMARY KEY,TitleId,TitleName, Publisher,Developer,
          ReleaseDate,Description, DiscNum,DiscsInSet);
          INSERT INTO ContentItems VALUES(1,0x454109EE,'FIFA 16 Disc 1','EA','Studio','2015','Text',1,2);
          INSERT INTO ContentItems VALUES(2,0x454109EE,'FIFA 16 Disc 2','','','','',2,2);
          INSERT INTO ContentItems VALUES(3,0x12345678,'Another game',NULL,NULL,NULL,NULL,0,0);
        """)
        db.close()
        w = self.w
        page = w.library
        w.tabs.setCurrentWidget(page)
        w.accept_packet(LOCAL, game_frame())
        page.fetch(settings)
        self.wait_for(lambda: w.files.worker is None)
        self.assertEqual(page.shelf.count(), 2, page.status.text())
        self.assertIsNone(w.files.settings)
        self.assertEqual(page.entries["454109EE"].discs, "1, 2")
        self.assertEqual(page.entries["454109EE"].name, "FIFA 16")
        self.assertEqual(len(page.stats["454109EE"]), 1)
        self.assertFalse(w.grab().isNull())
        for text, expected in [
            ("fifa", 1),
            ("12345678", 1),
            ("studio", 1),
            ("missing", 0),
            ("", 2),
        ]:
            page.search.setText(text)
            self.assertEqual(page.shelf.count(), expected)
        page.order.setCurrentIndex(2)
        page.details(page.shelf.item(0))
        self.assertIn("FIFA 16", page.dialog.windowTitle())
        page.dialog.accept()
        self.assertEqual(w.tabs.currentIndex(), 0)
        w.tabs.setCurrentWidget(page)
        page.details(page.shelf.item(0))
        from PySide6.QtWidgets import QPushButton

        next(
            b
            for b in page.dialog.findChildren(QPushButton)
            if b.text() == "Управление игрой"
        ).click()
        self.assertIs(w.tabs.currentWidget(), w.maintenance)
        self.assertEqual(w.maintenance.search.text(), "454109EE")
        self.assertIsNone(w.files.worker)
        w.back.click()
        self.assertIs(w.tabs.currentWidget(), page)
        dbfile.write_bytes(b"truncated")
        page.fetch(settings)
        self.wait_for(lambda: w.files.worker is None)
        self.assertEqual(page.shelf.count(), 2)
        self.assertIn("не обновлён", page.status.text())
        other = Window(self.path, ip=LOCAL, port=0, udp_only=True)
        self.addCleanup(other.close)
        self.assertEqual(other.library.entries, page.entries)
        self.assertTrue(other.library.refresh.isHidden())
        self.assertEqual(load_catalog(w.history.db, "127.0.0.2"), ([], None))
        with self.assertRaises(ValueError):
            parse_catalog(b"bad")
        with self.assertRaises(sqlite3.IntegrityError):
            save_catalog(w.history.db, LOCAL, [page.entries["454109EE"]] * 2)
        self.assertEqual(len(load_catalog(w.history.db, LOCAL)[0]), 2)

    def test_ftp_specs(self):
        folder, settings = self.start_ftp()
        root = folder.parent
        log = root / "Game/Data/Logs/debug.log"
        log.parent.mkdir(parents=True)
        log.write_text(
            '{"filter":"AuroraApp","message":"*** Dash version: 0.7b Rev1655 ***"}\n'
        )
        (root / "Usb0").mkdir()
        ini = root / "Hdd1/launch.ini"
        ini.parent.mkdir()
        ini.write_text("[Settings]\ntempbcast=false\ntemptime=10\ntempport=7030")
        cfg = self.root / "ftp.txt"
        cfg.write_text(
            "\n".join(
                f"{key}: {value}"
                for key, value in zip(("IP", "Port", "Login", "Password"), settings)
            )
        )
        w = self.w
        w.tabs.setCurrentWidget(w.specs)
        specs = w.specs
        before = w.files.credentials()
        with patch("specs.QFileDialog.getOpenFileName", return_value=(str(cfg), "")):
            specs.from_file.click()
        self.assertFalse(specs.refresh.isEnabled())
        w.accept_packet(LOCAL, FRAME)
        self.wait_for(lambda: w.files.worker is None)
        self.assertEqual(w.files.credentials(), before)
        self.assertIsNone(w.files.settings)
        self.assertIsNone(w.files.configured)
        self.assertIsNone(w.backups.worker)
        self.assertEqual(specs.remote["dash"].text(), "0.7b Rev1655")
        self.assertEqual(specs.remote["kernel"].text(), "—")
        self.assertEqual(specs.remote["drives"].text(), "Hdd1, Usb0")
        self.assertEqual(specs.remote["temptime"].text(), "10")
        self.assertIn("пакеты поступают", specs.ini_note.text())
        w.last -= 16
        w.tick()
        self.assertNotIn("пакеты поступают", specs.ini_note.text())
        log.write_bytes(b"x" * (512 * 1024 + 1))
        for field, value in zip(w.files.fields, settings):
            field.setText(value)
        specs.refresh.click()
        self.wait_for(lambda: w.files.worker is None)
        self.assertEqual(specs.remote["dash"].text(), "—")
        self.assertEqual(specs.remote["tempport"].text(), "7030")
        specs.fetch(("127.0.0.2", *settings[1:]))
        self.assertIsNone(w.files.worker)
        self.assertIn(LOCAL, specs.ftp_status.text())

    def test_full_background_shortcut_and_destination(self):
        from io import BytesIO

        from PIL import Image

        from full_background import FullBackground
        from live_themes import thumbnail
        from themes import background_catalog

        folder, settings = self.start_ftp(writable=True)
        skins = folder.parent / "Game/Skins"
        skins.mkdir(parents=True)
        original = skins / "Full background.xzp"
        original.write_bytes(b"keep")
        page = self.w.themes
        for field, value in zip(self.w.files.fields, settings):
            field.setText(value)
        sample = BytesIO()
        Image.new("RGB", (320, 180), "red").save(sample, "JPEG")
        with (
            patch("theme_ui.media_preview", side_effect=OSError),
            patch("theme_ui.download", return_value=sample.getvalue()),
            patch("theme_ui.background_catalog", return_value=background_catalog()[:2]),
            patch(
                "theme_ui.layer_preview",
                return_value=[thumbnail(Image.new("RGB", (120, 68), "green"))],
            ),
            patch(
                "full_background.build_full", return_value=b"synthetic skin"
            ) as assemble,
        ):
            self.w.tabs.setCurrentWidget(page)
            self.wait_for(lambda: page.loader is None)
            page.search.setText("full background")
            self.assertTrue(page.pick_full.isVisible())
            self.assertEqual(page.title.text(), "Full Background XM")
            self.assertIn("Theme", page.caption.text())
            self.assertIn("Full Background XM", page.apply_hint.text())
            page.install.click()
            self.wait_for(lambda: page.worker is None)
            choice = assemble.call_args.args[1]
            self.assertEqual(choice, FullBackground())
            self.assertEqual((skins / choice.name).read_bytes(), b"synthetic skin")
            page.list.setCurrentRow(page.list.currentRow() + 1)
            self.assertEqual(page.title.text(), "Full Background")
            page.pick_full.click()
            self.assertEqual(page.title.text(), choice.menu)
            page.pick_full.click()
            self.wait_for(lambda: page.loader is None)
            self.assertTrue(page.backgrounds.isChecked())
            self.assertTrue(page.full.isHidden())
            self.assertIn("Theme", page.apply_hint.text())
            (folder.parent / "Game/User/Backgrounds").mkdir(parents=True)
            for i in range(2):
                page.list.setCurrentRow(i)
                page.install.click()
                self.wait_for(lambda: page.worker is None)
                picture = page.pictures[i]
                self.assertEqual(
                    (
                        folder.parent / "Game/User/Backgrounds" / picture.name
                    ).read_bytes(),
                    picture.data,
                )
            self.assertEqual(assemble.call_count, 1)
            self.assertEqual(len(list(skins.iterdir())), 2)
            page.live.click()
            self.wait_for(lambda: not page.loader and not page.motion)
            self.assertTrue(page.full.isVisible())
            page.full.click()
            self.assertIn("XM Full", page.apply_hint.text())
            self.assertNotIn(choice.menu, page.apply_hint.text())
            page.full.click()
            self.assertIn("MatrixCodeNoMusic", page.apply_hint.text())
            self.assertEqual(original.read_bytes(), b"keep")

    def test_live_selection_ignores_stale_preview(self):
        from PIL import Image

        from live_themes import thumbnail

        page = self.w.themes
        started = threading.Event()
        frames = [
            thumbnail(Image.new("RGB", (120, 68), color)) for color in ("cyan", "blue")
        ]

        def load(root, palette, progress):
            if palette.menu == "MatrixCodeNoMusic":
                started.set()
                for i in range(100):
                    time.sleep(0.005)
                    progress("test", i, 100)
            return frames

        with (
            patch("theme_ui.media_preview", side_effect=OSError),
            patch("theme_ui.layer_preview", side_effect=load),
        ):
            page.live.click()
            self.w.tabs.setCurrentWidget(page)
            self.wait_for(lambda: started.is_set())
            page.list.setCurrentRow(2)
            page.list.setCurrentRow(3)
            self.wait_for(lambda: not page.motion and not page.loader)
            self.assertIn("Halo", page.caption.text())
            self.assertTrue(page.timer.isActive())
            self.w.tabs.setCurrentIndex(0)
            self.assertFalse(page.timer.isActive())
            self.w.tabs.setCurrentWidget(page)
            self.assertTrue(page.timer.isActive())
            page.list.setCurrentRow(0)
            page.skins.click()
            self.wait_for(lambda: not page.motion and not page.loader)
            self.assertFalse(page.timer.isActive())
            self.assertIn("Skin", page.apply_hint.text())

    def test_live_video_install(self):
        from PIL import Image

        from live_themes import thumbnail
        from test_live_themes import template, video_file

        folder, settings = self.start_ftp(writable=True)
        skins = folder.parent / "Game/Skins"
        skins.mkdir(parents=True)
        page = self.w.themes
        for field, value in zip(self.w.files.fields, settings):
            field.setText(value)
        path = video_file(self.root / "test.mp4")
        frames = [thumbnail(Image.new("RGB", (128, 72), c)) for c in ("red", "blue")]
        with (
            patch("theme_ui.media_preview", side_effect=OSError),
            patch("theme_ui.layer_preview", return_value=frames),
            patch("theme_ui.QFileDialog.getOpenFileName", return_value=(str(path), "")),
            patch("live_themes.load_template", return_value=template()),
        ):
            page.live.click()
            self.w.tabs.setCurrentWidget(page)
            self.wait_for(lambda: page.loader is None and page.motion is None)
            self.assertTrue(page.timer.isActive())
            self.assertEqual(page.list.count(), 5)
            page.pause.click()
            self.assertFalse(page.timer.isActive())
            page.pause.click()
            self.assertTrue(page.timer.isActive())
            page.list.setCurrentRow(3)
            self.wait_for(lambda: page.motion is None)
            self.assertIn("Halo", page.caption.text())
            for start in (0, 0.5):
                page.start_at.setValue(start)
                page.video.click()
                self.wait_for(lambda: page.worker is None)
                self.assertEqual(len(page.frames), 51, page.status.text())
                self.assertIn(page.video_skin.menu, page.apply_hint.text())
                self.assertEqual(page.list.count(), 6)
            self.assertFalse(list(skins.iterdir()))
            page.install.click()
            self.assertIs(page.worker, self.w.files.worker)
            self.wait_for(lambda: page.worker is None)
            dest = skins / page.video_skin.name
            self.assertEqual(dest.read_bytes(), page.video_skin.data)
            self.assertIsNone(self.w.files.worker)
            page.install.click()
            self.wait_for(lambda: page.worker is None)
            self.assertIn("уже на Xbox", page.status.text())
            dest.write_bytes(b"unrelated")
            page.install.click()
            self.wait_for(lambda: page.worker is None)
            self.assertEqual(dest.read_bytes(), b"unrelated")
            page.skins.click()
            self.wait_for(lambda: not page.loader and not page.motion)
            self.assertFalse(page.timer.isActive())
            self.assertTrue(page.pause.isHidden())

    def test_background_catalog_and_custom_upload(self):
        from io import BytesIO

        from PIL import Image

        from themes import background_catalog

        folder, settings = self.start_ftp(writable=True)
        dest = folder.parent / "Game/User/Backgrounds"
        dest.mkdir(parents=True)
        w, page = self.w, self.w.themes
        for field, value in zip(w.files.fields, settings):
            field.setText(value)
        sample = BytesIO()
        Image.new("RGB", (321, 180), "red").save(sample, "JPEG")
        with (
            patch("theme_ui.download", return_value=sample.getvalue()),
            patch("theme_ui.background_catalog", return_value=background_catalog()[:3]),
        ):
            page.backgrounds.click()
            w.tabs.setCurrentWidget(page)
            self.wait_for(lambda: page.loader is None)
        page.search.setText("assassin's creed rogue")
        self.assertIn("Rogue", page.title.text())
        self.assertIn("Theme", page.apply_hint.text())
        self.assertNotIn("Restart", page.apply_hint.text())
        chosen = page.pictures[page.list.currentRow()]
        self.assertTrue(page.install.isEnabled())
        page.install.click()
        self.assertIs(page.worker, w.files.worker)
        self.wait_for(lambda: page.worker is None)
        self.assertIn("Фон передан", page.status.text())
        self.assertEqual((dest / chosen.name).read_bytes(), chosen.data)
        self.assertIsNone(w.files.worker)
        page.install.click()
        self.wait_for(lambda: page.worker is None)
        self.assertIn("уже на Xbox", page.status.text())
        user = self.root / "private.png"
        Image.new("RGB", (110, 240), "blue").save(user)
        original = user.read_bytes()
        with patch(
            "theme_ui.QFileDialog.getOpenFileName", return_value=(str(user), "")
        ):
            page.pick.click()
            self.wait_for(lambda: page.worker is None)
        self.assertIn("Своя", page.title.text())
        self.assertNotIn("private", page.custom.name)
        self.assertIn(page.custom.name, page.apply_hint.text())
        self.assertTrue(page.install.isEnabled())
        page.install.click()
        self.wait_for(lambda: page.worker is None)
        self.assertEqual((dest / page.custom.name).read_bytes(), page.custom.data)
        self.assertEqual(user.read_bytes(), original)
        (dest / page.custom.name).write_bytes(b"other")
        page.install.click()
        self.wait_for(lambda: page.worker is None)
        self.assertIn("отличается", page.status.text())
        self.assertEqual((dest / page.custom.name).read_bytes(), b"other")
        self.assertEqual(len(list(dest.iterdir())), 2)
        with patch("theme_ui.media_preview", side_effect=OSError):
            page.skins.click()
            self.wait_for(lambda: page.loader is None)
        self.assertIn("Skin", page.apply_hint.text())
        self.assertTrue(page.pick.isHidden())

    def test_background_offline_and_cancel(self):
        from PIL import Image

        from themes import deliver_background

        folder, settings = self.start_ftp(writable=True)
        dest = folder.parent / "Game/User/Backgrounds"
        dest.mkdir(parents=True)
        page = self.w.themes
        with patch("theme_ui.download", side_effect=OSError):
            page.backgrounds.click()
            self.w.tabs.setCurrentWidget(page)
            self.wait_for(lambda: page.loader is None)
        self.assertFalse(page.install.isEnabled())
        self.assertIn("недоступен", page.preview.text())
        path = self.root / "local.png"
        path.write_bytes(b"bad")
        with patch(
            "theme_ui.QFileDialog.getOpenFileName", return_value=(str(path), "")
        ):
            page.pick.click()
            self.wait_for(lambda: page.worker is None)
            self.assertFalse(page.install.isEnabled())
            Image.new("RGB", (120, 80), "green").save(path)
            page.pick.click()
            self.wait_for(lambda: page.worker is None)
        self.assertTrue(page.install.isEnabled())

        def cancel(stage, done, total):
            if stage == "Сверка с Xbox":
                raise InterruptedError

        with self.assertRaises(InterruptedError):
            deliver_background(settings, page.custom, cancel)
        self.assertFalse(list(dest.iterdir()))

    def test_theme_community_and_saved_ftp(self):
        from test_themes import sample
        from themes import media_catalog

        folder, settings = self.start_ftp(writable=True)
        skins = folder.parent / "Game/Skins"
        skins.mkdir(parents=True)
        w, page = self.w, self.w.themes
        config = self.root / "private.txt"
        config.write_text(
            "\n".join(
                f"{key}: {value}"
                for key, value in zip(("IP", "Port", "Login", "Password"), settings)
            )
        )
        w.store.art.configure(config)
        with patch("theme_ui.media_preview", side_effect=OSError):
            w.tabs.setCurrentWidget(page)
            self.wait_for(lambda: page.loader is None)
        self.assertEqual(page.credentials(), settings)
        self.assertEqual(page.list.count(), len(media_catalog()) + 1)
        self.assertIn("Black Flag", page.apply_hint.text())
        self.assertTrue(page.accent.isHidden())
        page.search.setText("not-in-catalog")
        self.assertFalse(page.install.isEnabled())
        page.search.setText("halo 4")
        self.assertIn("«Halo»", page.apply_hint.text())
        self.assertTrue(page.install.isEnabled())
        self.assertIn("BACK", page.apply_hint.text())
        chosen = page.accent.currentData()
        doc, data = sample()
        from dataclasses import replace

        from themes import parse_catalog

        asset = replace(
            chosen, size=len(data), sha=parse_catalog(doc)[0].colors["Blue"].sha
        )
        page.accent.setItemData(0, asset)
        with (
            patch(
                "themes.media_catalog",
                return_value=[
                    replace(page.palettes[page.list.currentRow()], colors={"": asset})
                ],
            ),
            patch("themes.fetch", return_value=data) as fetch,
        ):
            page.install.click()
            self.assertIs(w.files.worker, page.worker)
            self.wait_for(lambda: page.worker is None)
            self.assertIn("Halo%204.xzp", fetch.call_args.args[0])
            self.assertEqual((skins / "Halo 4.xzp").read_bytes(), data)
            self.assertIsNone(w.files.worker)

    def xex_fixture(self):
        from PIL import Image

        from store import xex_package
        from store_art import EMPTY
        from test_xex import make_xex

        folder, settings = self.start_ftp(writable=True)
        self.w.files.configured = settings
        launch, _ = make_xex(self.root)
        game = xex_package(launch)
        dbdir = folder.parent / "Game/Data/Databases"
        dbdir.mkdir(parents=True)
        db = sqlite3.connect(dbdir / "content.db")
        self.addCleanup(db.close)
        db.execute(
            "CREATE TABLE ContentItems(Id INTEGER PRIMARY KEY, TitleId,MediaId,Directory,Executable)"
        )
        path = r"\Content\GAMES_FREEBOT\Test Game [415608CB]"
        db.execute(
            "INSERT INTO ContentItems VALUES(57,0x415608CB,0x01234567,?,'default.xex')",
            (path,),
        )
        db.execute(
            "INSERT INTO ContentItems VALUES(56,0x415608CB,0x01234567,?,'not.xex')",
            (path,),
        )
        db.commit()
        dest = (
            folder.parent
            / "Usb0"
            / path.replace(chr(92), "/").strip("/")
            / "default.xex"
        )
        dest.parent.mkdir(parents=True)
        dest.write_bytes(launch.read_bytes())
        cover = folder.parent / "Game/Data/GameData/415608CB_00000039/GC415608CB.asset"
        cover.parent.mkdir(parents=True)
        cover.write_bytes(EMPTY)
        local = self.root / "covers"
        local.mkdir(exist_ok=True)
        Image.new("RGB", (900, 600), "blue").save(local / "415608CB-full.jpg")
        return game, db, dest, cover, settings

    def test_replace_one_unknown_xex_cover_after_confirmation(self):
        game, db, _, cover, _ = self.xex_fixture()
        db.execute("UPDATE ContentItems SET TitleId=0x545407D8 WHERE Id=56")
        db.commit()
        old = b"unknown cover bytes"
        cover.write_bytes(old)
        other = cover.parent.parent / "545407D8_00000038/GC545407D8.asset"
        other.parent.mkdir()
        other.write_bytes(b"untouched")
        art = self.w.store.art
        dialog = self.w.cover_window
        dialog.present()
        dialog.repair.click()
        self.wait_for(lambda: not art.check)
        self.assertEqual(cover.read_bytes(), old)
        row = dialog.rows[game.title_id]
        self.assertEqual(row.text(3), "Формат обложки неизвестен")
        dialog.view.setCurrentItem(row)
        with patch("cover_ui.confirm", return_value=False):
            dialog.replace_button.click()
            self.assertIsNone(art.check)
        with patch("cover_ui.confirm", return_value=True):
            dialog.replace_button.click()
        self.wait_for(lambda: not art.check)
        self.assertEqual(
            cover.read_bytes(),
            (self.root / "covers/aurora/415608CB.asset").read_bytes(),
        )
        backups = self.root / "cover-backups" / LOCAL
        self.assertEqual(
            next(backups.glob("415608CB_00000039-*.asset")).read_bytes(), old
        )
        self.assertEqual(other.read_bytes(), b"untouched")
        self.assertEqual(art.console_titles, {"415608CB", "545407D8"})

    def test_xex_discovery_and_send_without_pc_game(self):
        from store_art import EMPTY

        game, db, _, cover, _ = self.xex_fixture()
        db.execute("DELETE FROM ContentItems WHERE Id=56")
        db.commit()
        art = self.w.store.art
        dialog = self.w.cover_window
        dialog.present()
        self.assertTrue(dialog.verify.isEnabled())
        dialog.verify.click()
        self.wait_for(lambda: not art.check)
        self.assertEqual(art.xex, {game.title_id: game.key})
        self.assertEqual(cover.read_bytes(), EMPTY)
        self.assertFalse(art.pending)
        self.assertTrue(dialog.send_xex.isVisible())
        dialog.send_xex.click()
        self.wait_for(lambda: not art.job)
        self.assertEqual(
            art.results[game.title_id][1], "Передана на Xbox", dialog.message.text()
        )
        self.assertEqual(
            cover.read_bytes(),
            (self.root / "covers/aurora/415608CB.asset").read_bytes(),
        )
        self.assertEqual(
            (
                self.root / "cover-backups" / LOCAL / "415608CB_00000039.asset"
            ).read_bytes(),
            EMPTY,
        )
        self.assertFalse(art.pending)
        self.assertIsNone(self.w.files.worker)

    def test_xex_cover_local_request_retry_and_restart(self):
        from store_art import EMPTY
        from store_queue import ArtQueue

        game, _db, dest, cover, _settings = self.xex_fixture()
        original = dest.read_bytes()
        dest.write_bytes(original + b"changed")
        page = self.w.store
        page.games = [game]
        art = page.art
        art.refresh(page.games)
        self.wait_for(lambda: not art.job)
        dialog = self.w.cover_window
        dialog.present()
        self.assertTrue(dialog.send_xex.isVisible())
        dialog.send_xex.click()
        self.wait_for(lambda: not art.job)
        self.assertIn(game.key, art.pending)
        self.assertEqual(art.status[game.key], "Копия XEX отличается")
        self.assertEqual(cover.read_bytes(), EMPTY)
        art.wakeup.stop()
        dest.write_bytes(original)
        restored = ArtQueue(self.root, LOCAL, self.w.library)
        restored.restore()
        self.wait_for(lambda: not restored.job)
        self.assertFalse(restored.pending)
        self.assertEqual(restored.results[game.title_id][1], "Передана на Xbox")
        self.assertEqual(
            cover.read_bytes(),
            (self.root / "covers/aurora/415608CB.asset").read_bytes(),
        )
        cover.write_bytes(b"custom")
        restored.enqueue(game.key, art.pending[game.key], immediate=True)
        self.wait_for(lambda: not restored.job)
        self.assertEqual(restored.results[game.title_id][1], "Уже есть на Xbox")
        self.assertEqual(cover.read_bytes(), b"custom")

    def test_xex_rejects_bad_metadata_and_paths(self):
        import hashlib

        from store_art import EMPTY, deliver, prepare

        game, db, dest, cover, settings = self.xex_fixture()
        self.assertEqual(prepare(self.root / "covers", game.title_id, False), "Готова")
        digest = hashlib.sha256(dest.read_bytes()).hexdigest()

        def send():
            return deliver(self.root, settings, game.key, digest)

        db.execute("UPDATE ContentItems SET MediaId=0 WHERE Id=57")
        db.commit()
        self.assertEqual(send(), ("Жду сканирования Aurora", False))
        db.execute(
            "UPDATE ContentItems SET MediaId=0x01234567, Directory='/Content/GAMES_FREEBOT/../x' WHERE Id=57"
        )
        db.commit()
        with self.assertRaisesRegex(ValueError, "Другой путь"):
            send()
        db.execute(
            "UPDATE ContentItems SET Directory='/Content/GAMES_FREEBOT/415608CB/XEX' WHERE Id=57"
        )
        db.commit()
        self.assertEqual(send(), ("Жду XEX на USB", False))
        legacy = dest.parent.parent / "415608CB/XEX/default.xex"
        legacy.parent.mkdir(parents=True)
        raw = bytearray(dest.read_bytes())
        raw[76] = 0x42
        legacy.write_bytes(raw)
        with self.assertRaisesRegex(ValueError, "Другое издание"):
            send()
        legacy.write_bytes(dest.read_bytes())
        db.execute("UPDATE ContentItems SET Executable='default.xex' WHERE Id=56")
        db.commit()
        with self.assertRaisesRegex(ValueError, "Несколько записей"):
            send()
        self.assertEqual(cover.read_bytes(), EMPTY)
        db.execute("DELETE FROM ContentItems WHERE Id=56")
        db.commit()
        self.assertEqual(send(), ("Передана на Xbox", True))

    def test_auto_repair_is_opt_in_and_waits_for_idle_ftp(self):
        from store_queue import ArtQueue

        art = self.w.store.art
        dialog = self.w.cover_window
        self.assertFalse(art.auto_enabled)
        dialog.auto.click()
        self.assertTrue(art.auto_timer.isActive())
        restored = ArtQueue(self.root, LOCAL, self.w.library)
        self.assertTrue(restored.auto_enabled)
        self.assertFalse(ArtQueue(self.root, "127.0.0.2", self.w.library).auto_enabled)
        art.auto_scan()
        self.assertIsNone(art.check)
        self.w.files.settings = (LOCAL, "21", "tester", "dummy")
        self.w.files.worker = object()
        art.auto_scan()
        self.assertIsNone(art.check)
        self.w.files.worker = None
        with patch("store_queue.check_covers", return_value=[]) as scan:
            art.auto_scan()
            self.wait_for(lambda: not art.check)
            self.assertTrue(scan.call_args.kwargs["repair"])
            self.assertTrue(scan.call_args.kwargs["damaged_only"])
            self.assertEqual(art.auto_timer.interval(), 3600000)
            dialog.auto.click()
            self.assertFalse(art.auto_timer.isActive())
            self.assertFalse(art.auto_path.exists())
            art.auto_scan()
            self.assertEqual(scan.call_count, 1)

    def test_cover_states_and_retry(self):
        w = self.w
        art = w.store.art
        dialog = w.cover_window
        title = "545407D8"
        key = title + "_" + "1" * 20
        art.titles = [title]
        art.prepared[title] = "Готова"
        art.record(title, "Пустая обложка")
        dialog.present()
        self.assertEqual(dialog.rows[title].text(2), "Нет отправки")
        self.assertFalse(dialog.retry.isEnabled())
        self.assertIn("не запланирована", dialog.hint.text())
        art.enqueue(key, "1" * 64)
        self.assertIn("через", dialog.hint.text())
        art.status[key] = "Жду игру на USB"
        art.changed.emit()
        self.assertIn("Usb0", dialog.hint.text())
        dialog.retry.click()
        self.assertIn("FTP", dialog.rows[title].text(2))
        self.assertFalse(dialog.retry.isEnabled())
        w.files.configured = (LOCAL, "21", "tester", "dummy")
        events = []
        art.changed.connect(lambda: events.append(dialog.rows[title].text(2)))

        def upload(root, settings, key, digest, progress):
            progress("Отправляю на Xbox · 42%")
            progress("Проверяю запись на Xbox")
            return "Передана на Xbox", True

        with patch("store_queue.deliver", side_effect=upload):
            art.pump()
            self.wait_for(lambda: not art.job)
        self.assertIn("Отправляю на Xbox · 42%", events)
        self.assertIn("Проверяю запись на Xbox", events)
        self.assertEqual(dialog.rows[title].text(3), "Передана на Xbox")
        self.assertFalse(art.pending)
        art.prepared[title] = "Ошибка обложки"
        art.retry[title] = time.monotonic() + 120
        art.changed.emit()
        self.assertTrue(dialog.retry.isEnabled())
        self.assertIn("Повтор через", dialog.hint.text())

        def prepare(root, title, online, progress):
            progress("Скачиваю на ПК")
            return "Готова"

        with patch("store_queue.prepare", side_effect=prepare):
            dialog.retry.click()
            self.wait_for(lambda: not art.job)
        self.assertIn("Скачиваю на ПК", events)
        self.assertFalse(art.pending)

    def test_theme_install_from_catalog(self):
        from test_themes import sample

        folder, settings = self.start_ftp(writable=True)
        skins = folder.parent / "Game/Skins"
        skins.mkdir(parents=True)
        w, page = self.w, self.w.themes
        doc, data = sample()
        with patch("themes.fetch", side_effect=[doc, data]) as fetch:
            page.source.setCurrentIndex(1)
            w.rail.buttons[w.tabs.indexOf(page)].click()
            self.wait_for(lambda: page.loader is None)
            self.assertEqual(page.accent.currentText(), "Blue")
            for field, value in zip(w.files.fields, ("127.0.0.2", *settings[1:])):
                field.setText(value)
            page.install.click()
            self.assertIsNone(page.worker)
            self.assertIn("FTP", page.status.text())
            w.files.fields[0].setText(LOCAL)
            page.install.click()
            self.wait_for(lambda: page.worker is None)
            self.assertIn("Тема установлена", page.status.text())
            name = page.accent.currentData().name
            self.assertEqual((page.root / name).read_bytes(), data)
            self.assertEqual((skins / name).read_bytes(), data)
            page.install.click()
            self.wait_for(lambda: page.worker is None)
            self.assertIn("уже установлена", page.status.text())
            (skins / name).rename(skins / name.lower())
            (skins / name.lower()).write_bytes(b"existing")
            page.install.click()
            self.wait_for(lambda: page.worker is None)
            self.assertIn("отличается", page.status.text())
            self.assertEqual(list(skins.iterdir()), [skins / name.lower()])
            self.assertEqual((skins / name.lower()).read_bytes(), b"existing")
            self.assertEqual(fetch.call_count, 2)

    def test_theme_interruption_cleans_temp(self):
        from test_themes import sample
        from themes import deliver, parse_catalog

        folder, settings = self.start_ftp(writable=True)
        skins = folder.parent / "Game/Skins"
        skins.mkdir(parents=True)
        doc, data = sample()
        asset = parse_catalog(doc)[0].colors["Blue"]

        def cancel(stage, done, total):
            if stage == "Сверка с Xbox":
                raise InterruptedError

        with self.assertRaises(InterruptedError):
            deliver(settings, asset, data, cancel)
        self.assertFalse(list(skins.iterdir()))

    def test_ftp_remember_restore_and_forget(self):
        import ftp_profile
        from console_config import saved_ip
        from files import Files

        _, settings = self.start_ftp()
        files = self.w.files
        with (
            patch("console_config.data_dir", return_value=self.root),
            patch("ftp_profile.vault") as vault,
        ):
            store = vault.return_value
            for field, value in zip(files.fields, settings):
                field.setText(value)
            files.connect_button.click()
            self.wait_for(lambda: files.worker is None)
            self.assertEqual(saved_ip(), LOCAL)
            self.assertTrue(ftp_profile.enabled(LOCAL))
            store.set_password.assert_called_once()
            store.get_password.return_value = store.set_password.call_args.args[-1]
            self.assertNotIn(settings[-1], ftp_profile.marker(LOCAL).read_text())
            reopened = Files()
            reopened.restore_ftp()
            self.wait_for(lambda: reopened.worker is None)
            self.assertEqual(reopened.credentials(), settings)
            self.assertEqual(reopened.settings, settings)
            self.assertTrue(reopened.refresh.isEnabled())
            self.assertEqual(reopened.tree.topLevelItemCount(), 1)
            store.set_password.assert_called_once()
            reopened.fields[0].setText("127.0.0.2")
            self.assertEqual(reopened.credentials()[3], "")
            self.assertFalse(reopened.forget.isEnabled())
            reopened.fields[0].setText(LOCAL)
            reopened.forget.click()
            self.wait_for(lambda: reopened.worker is None)
            self.assertFalse(ftp_profile.enabled(LOCAL))
            self.assertIsNone(reopened.configured)
            self.assertEqual(reopened.credentials(), DEFAULT)
            self.assertEqual(saved_ip(), LOCAL)
            store.delete_password.assert_called_once_with(
                ftp_profile.service(LOCAL), "ftp"
            )
            reopened.restore_ftp()
            self.assertIsNone(reopened.worker)

    def test_ftp_offline_and_locked_vault(self):
        import ftp_profile
        from files import Files

        settings = (LOCAL, "2121", "tester", "secret-demo-ftp")
        files = Files()
        with (
            patch("console_config.data_dir", return_value=self.root),
            patch("ftp_profile.vault") as vault,
            patch("files.request") as request,
        ):
            store = vault.return_value
            for field, value in zip(files.fields, settings):
                field.setText(value)
            request.side_effect = TimeoutError()
            files.connect_button.click()
            self.wait_for(lambda: not files.worker)
            store.set_password.assert_not_called()
            self.assertFalse(ftp_profile.enabled(LOCAL))
            ftp_profile.remember(settings)
            store.get_password.return_value = store.set_password.call_args.args[-1]
            files.restore_ftp()
            self.wait_for(lambda: not files.worker)
            self.assertEqual(files.credentials(), settings)
            self.assertIsNone(files.settings)
            self.assertTrue(ftp_profile.enabled(LOCAL))
            store.set_password.side_effect = RuntimeError(settings[-1])
            request.side_effect = None
            request.return_value = []
            files.connect_button.click()
            self.wait_for(lambda: not files.worker)
            self.assertEqual(files.settings, settings)
            self.assertIn("Не удалось запомнить", files.status.text())
            self.assertNotIn(settings[-1], files.status.text())
            for path in self.root.glob("*"):
                if path.is_file():
                    self.assertNotIn(settings[-1].encode(), path.read_bytes())
            with self.assertRaises(ftp_profile.ProfileError):
                ftp_profile.restore("127.0.0.2")

    def test_ftp(self):
        _folder, settings = self.start_ftp()
        w = self.w
        w.findChild(QTabWidget).setCurrentIndex(1)
        files = w.files
        for field, value in zip(files.fields, settings):
            field.setText(value)
        files.remember.setChecked(False)
        files.connect_button.click()
        w.accept_packet(LOCAL, FRAME)
        self.wait_for(lambda: files.worker is None)
        self.assertEqual(files.settings, settings, files.status.text())
        files.tree.setCurrentItem(files.tree.topLevelItem(0))
        files.open_item()
        self.wait_for(lambda: files.worker is None)
        self.assertEqual(files.path, ("My Games",))
        files.tree.setCurrentItem(files.tree.topLevelItem(0))
        files.search.setText("hidden")
        self.assertTrue(files.tree.filtered_empty)
        self.assertFalse(files.copy.isEnabled())
        files.search.setText("TEST")
        self.assertFalse(files.tree.filtered_empty)
        files.tree.setCurrentItem(files.tree.topLevelItem(0))
        dest = self.root / "copy.bin"
        with patch("files.QFileDialog.getSaveFileName", return_value=(str(dest), "")):
            files.copy.click()
        self.wait_for(lambda: files.worker is None)
        self.assertEqual(dest.read_bytes(), FRAME)
        files.up.click()
        self.wait_for(lambda: files.worker is None)
        self.assertEqual(files.path, ())
        with self.assertRaises(ftplib.error_perm):
            request(settings, (), ("missing.bin", dest))
        self.assertEqual(dest.read_bytes(), FRAME)
        self.assertEqual(len(w.rows), 1)

    def test_automatic_backup(self):
        folder, settings = self.start_ftp()
        content = folder.parent / "Hdd1" / "Content"
        game = content / "E000000000000001" / "454109EE"
        save = game / "00000001" / "Career 1"
        for path in (
            save,
            game / "00000002" / "DLC",
            content / "0000000000000000" / "454109EE" / "00000001" / "skip",
        ):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"save 1")
        w = self.w
        for field, value in zip(w.files.fields, settings):
            field.setText(value)
        w.files.configured = settings
        ui = w.backups
        ui.observe(False)
        self.assertIsNone(ui.worker)
        ui.auto.click()
        ui.observe(True)
        self.assertIsNone(ui.worker)
        ui.auto.click()
        ui.observe(True)
        self.assertIsNotNone(ui.worker)
        self.wait_for(lambda: ui.worker is None)
        self.assertEqual(ui.view.topLevelItemCount(), 1, ui.status.text())
        ui.observe(True)
        self.assertIsNone(ui.worker)
        first = next(ui.folder.glob("*.zip"))
        name = save.relative_to(folder.parent).as_posix()
        self.assertEqual(list(verify(first)), [name])
        self.assertFalse(backup(settings, ui.folder)[1])
        save.write_bytes(b"save 2")
        second, created, count = backup(settings, ui.folder)
        self.assertTrue(created)
        self.assertEqual(count, 1)
        with ZipFile(first) as old, ZipFile(second) as new:
            self.assertEqual(old.read(name), b"save 1")
            self.assertEqual(new.read(name), b"save 2")
        with self.assertRaises(InterruptedError):
            backup(settings, ui.folder, cancelled=lambda: True)
        self.assertEqual(len(list(ui.folder.glob("*.zip"))), 2)
        ui.check()
        self.wait_for(lambda: ui.worker is None)
        self.assertIn("пройдена", ui.status.text())
