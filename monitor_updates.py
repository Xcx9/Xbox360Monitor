"""Portable Windows builds only. Stage verified releases without touching live files."""

import hashlib
import json
import logging
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
import zipfile
from pathlib import Path, PureWindowsPath
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, build_opener

from console_config import data_dir

VERSION = "0.2.1"
REPO = "Xcx9/Xbox360Monitor"
API = f"https://api.github.com/repos/{REPO}/releases/latest"
ASSET = "Xbox360Monitor-Windows-x64.zip"
APP = "Xbox360Monitor"
EXE = APP + ".exe"
LIMIT = 512 * 1024**2
HOSTS = {
    "api.github.com",
    "github.com",
    "release-assets.githubusercontent.com",
    "objects.githubusercontent.com",
}


def version(value):
    if not isinstance(value, str) or not re.fullmatch(
        r"(?:0|[1-9][0-9]{0,7})(?:\.(?:0|[1-9][0-9]{0,7})){2}", value
    ):
        raise ValueError("Invalid stable version")
    return tuple(map(int, value.split(".")))


class GitHubRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        target = urlsplit(newurl)
        if target.scheme != "https" or target.netloc not in HOSTS:
            raise ValueError("Unexpected redirect")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def latest(opener):
    with opener.open(API, timeout=10) as response:
        raw = response.read(1024**2 + 1)
    if len(raw) > 1024**2:
        raise ValueError("Release metadata too large")
    release = json.loads(raw)
    if release["draft"] or release["prerelease"]:
        return None
    tag = release["tag_name"]
    if not tag.startswith("v") or version(tag[1:]) <= version(VERSION):
        return None
    url = f"https://github.com/{REPO}/releases/download/{tag}/{ASSET}"
    for asset in release["assets"]:
        if asset["name"] != ASSET:
            continue
        digest = asset.get("digest") or ""
        if (
            asset["browser_download_url"] != url
            or asset["state"] != "uploaded"
            or not re.fullmatch("sha256:[0-9a-f]{64}", digest)
            or not 0 < asset["size"] <= LIMIT
        ):
            raise ValueError("Invalid release asset")
        return tag[1:], url, asset["size"], digest[7:]
    return None


def download(opener, url, size, digest, path):
    checksum = hashlib.sha256()
    remaining = size
    with opener.open(url, timeout=30) as src, path.open("xb") as dst:
        while chunk := src.read(256 * 1024):
            remaining -= len(chunk)
            if remaining < 0:
                raise ValueError("Unexpected download size")
            checksum.update(chunk)
            dst.write(chunk)
    if remaining or checksum.hexdigest() != digest:
        raise ValueError("Release checksum failed")


def unpack(path, dest):
    with zipfile.ZipFile(path) as archive:
        if len(archive.infolist()) > 15000:
            raise ValueError("Too many files")
        budget = 2 * 1024**3
        seen = set()
        for entry in archive.infolist():
            parts = entry.filename.removesuffix("/").split("/")
            budget -= entry.file_size
            key = tuple(p.casefold() for p in parts)
            if (
                entry.orig_filename != entry.filename
                or parts[0] != APP
                or budget < 0
                or key in seen
                or stat.S_ISLNK(entry.external_attr >> 16)
                or any(
                    not p
                    or p.endswith((" ", "."))
                    or not p.isprintable()
                    or re.search(r'[\\:*?"<>|]', p)
                    or PureWindowsPath(p).is_reserved()
                    for p in parts
                )
            ):
                raise ValueError("Unsafe release archive")
            seen.add(key)
            target = dest.joinpath(*parts)
            if entry.is_dir():
                target.mkdir(parents=True, exist_ok=True)
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                with archive.open(entry) as src, target.open("xb") as dst:
                    shutil.copyfileobj(src, dst)
    if not (dest / APP / EXE).is_file():
        raise ValueError("Missing monitor executable")


def environment():
    return dict(os.environ, PYINSTALLER_RESET_ENVIRONMENT="1")


def stage(root, opener):
    release = latest(opener)
    if release is None:
        return
    number, url, size, digest = release
    target = root / number
    if target.exists():
        return
    with tempfile.TemporaryDirectory(dir=root, prefix="pending-") as directory:
        work = Path(directory)
        download(opener, url, size, digest, work / ASSET)
        unpack(work / ASSET, work)
        folder = work / APP
        subprocess.run(
            [str(folder / EXE), "--smoke-test", "--expect-version", number],
            check=True,
            timeout=90,
            cwd=folder,
            env=dict(environment(), QT_QPA_PLATFORM="offscreen"),
        )
        (folder / ".ready").write_text(number, encoding="ascii")
        folder.rename(target)


def enabled():
    if sys.platform != "win32" or not getattr(sys, "frozen", False):
        return False
    import ctypes

    return (
        not ctypes.windll.shell32.IsUserAnAdmin()
        and not os.getenv("XM_NO_UPDATE")
        and not (data_dir() / "disable-updates.txt").exists()
    )


def launch_installed(root, args):
    # A cached copy will only hand off to a strictly newer build.
    candidates = []
    for folder in root.iterdir():
        try:
            number = version(folder.name)
            if (
                number > version(VERSION)
                and (folder / EXE).is_file()
                and (folder / ".ready").read_text("ascii") == folder.name
            ):
                candidates.append((number, folder))
        except (OSError, ValueError):
            continue
    for _, folder in sorted(candidates, reverse=True):
        try:
            subprocess.Popen([str(folder / EXE), *args], env=environment())
            return True
        except OSError:
            continue
    return False


def redirect(args):
    try:
        return enabled() and launch_installed(data_dir() / "updates", args)
    except OSError:
        return False


def check():
    root = data_dir() / "updates"
    try:
        root.mkdir(parents=True, exist_ok=True)
        stamp = root / "checked"
        if stamp.exists() and 0 <= time.time() - stamp.stat().st_mtime < 6 * 3600:
            return
        stage(root, build_opener(GitHubRedirect()))
        stamp.touch()
        (root / "error.txt").unlink(missing_ok=True)
    except (
        OSError,
        ValueError,
        TypeError,
        KeyError,
        AttributeError,
        RuntimeError,
        subprocess.SubprocessError,
        zipfile.BadZipFile,
    ) as exc:
        # Keep network errors and signed redirect URLs out of the GUI and logs.
        try:
            (root / "error.txt").write_text(type(exc).__name__, encoding="ascii")
        except OSError:
            logging.getLogger(__name__).warning("Cannot save update status")


def start():
    if enabled():
        threading.Thread(target=check, daemon=True, name="release-check").start()
