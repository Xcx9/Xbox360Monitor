"""Offline release checks. No executable from the fixture is ever run."""

import hashlib
import io
import json
import subprocess
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import Mock, patch

import monitor_updates as updates


class UpdateTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        mock_version = patch.object(updates, "VERSION", "0.2.1")
        mock_version.start()
        self.addCleanup(mock_version.stop)
        self.asset = {
            "name": updates.ASSET,
            "state": "uploaded",
            "browser_download_url": f"https://github.com/{updates.REPO}/releases/download/v0.3.0/{updates.ASSET}",
        }
        self.info = {
            "tag_name": "v0.3.0",
            "draft": False,
            "prerelease": False,
            "assets": [self.asset],
        }
        self.prepare()

    def prepare(self, extra=None):
        data = io.BytesIO()
        with zipfile.ZipFile(data, "w") as archive:
            archive.writestr(updates.APP + "/", b"")
            archive.writestr(updates.APP + "/" + updates.EXE, b"synthetic")
            archive.writestr(updates.APP + "/_internal/ui/en.catalog", b"{}")
            if extra:
                archive.writestr(extra, b"bad")
        self.raw = data.getvalue()
        # On Windows ZipFile.writestr normalizes backslashes. Preserve the
        # malformed path in both the local header and central directory.
        if extra and "\\" in extra:
            self.raw = self.raw.replace(
                extra.replace("\\", "/").encode(), extra.encode()
            )
        self.asset.update(
            size=len(self.raw), digest="sha256:" + hashlib.sha256(self.raw).hexdigest()
        )

    def opener(self):
        obj = Mock()
        obj.open.side_effect = [
            io.BytesIO(json.dumps(self.info).encode()),
            io.BytesIO(self.raw),
        ]
        return obj

    def test_stage_and_next_launch(self):
        with patch("subprocess.run") as smoke:
            updates.stage(self.root, self.opener())
            self.assertEqual(
                smoke.call_args.args[0][1:],
                ["--smoke-test", "--expect-version", "0.3.0"],
            )
        with patch("subprocess.Popen") as launch:
            self.assertTrue(updates.launch_installed(self.root, ["--themes"]))
            self.assertEqual(
                launch.call_args.args[0],
                [str(self.root / "0.3.0" / updates.EXE), "--themes"],
            )
            launch.side_effect = OSError()
            self.assertFalse(updates.launch_installed(self.root, []))
        with patch.object(updates, "VERSION", "0.3.0"):
            self.assertFalse(updates.launch_installed(self.root, []))

    def test_corrupt_or_partial(self):
        original = self.raw
        for data in (original[:-1], original + b"x", b"x" + original[1:]):
            self.raw = data
            with self.assertRaises(ValueError):
                updates.stage(self.root, self.opener())
            self.assertFalse(list(self.root.iterdir()))

    def test_failed_smoke(self):
        with (
            patch(
                "subprocess.run", side_effect=subprocess.CalledProcessError(1, "test")
            ),
            self.assertRaises(subprocess.CalledProcessError),
        ):
            updates.stage(self.root, self.opener())
        self.assertFalse(list(self.root.iterdir()))

    def test_ignore_unreleased_and_downgrade(self):
        for fields in (
            {"draft": True},
            {"prerelease": True},
            {"tag_name": "v0.1.9"},
            {"tag_name": "v0.2.1"},
        ):
            with patch.dict(self.info, fields):
                self.assertIsNone(updates.latest(self.opener()))
        self.assertGreater(updates.version("0.10.0"), updates.version("0.9.9"))

    def test_invalid_asset(self):
        for fields in (
            {"digest": None},
            {"browser_download_url": "https://example.org/a"},
            {"size": updates.LIMIT + 1},
        ):
            with patch.dict(self.asset, fields), self.assertRaises(ValueError):
                updates.latest(self.opener())

    def test_unsafe_paths(self):
        for name in (
            "../outside",
            "X/other",
            "Xbox360Monitor/../file",
            "Xbox360Monitor/CON",
            "Xbox360Monitor/x:stream",
            "Xbox360Monitor/a\\b",
        ):
            self.prepare(name)
            with self.subTest(name=name), patch("subprocess.run") as smoke:
                with self.assertRaises(ValueError):
                    updates.stage(self.root, self.opener())
                smoke.assert_not_called()
        self.assertFalse(list(self.root.iterdir()))

    def test_bad_redirect(self):
        for url in ("http://github.com/file", "https://example.org/file"):
            with self.assertRaises(ValueError):
                updates.GitHubRedirect().redirect_request(None, None, 302, "", {}, url)

    def test_offline_then_success(self):
        with (
            patch.object(updates, "data_dir", return_value=self.root),
            patch.object(updates, "stage", side_effect=[OSError(), None]) as run,
        ):
            updates.check()
            self.assertTrue((self.root / "updates/error.txt").exists())
            updates.check()
            updates.check()
            self.assertEqual(run.call_count, 2)
            self.assertFalse((self.root / "updates/error.txt").exists())
