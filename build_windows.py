"""Build and smoke-test the portable Windows x64 distribution."""

import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def main():
    if sys.platform != "win32" or sys.maxsize < 2**32:
        raise SystemExit("Для сборки нужен Windows x64 с Python 3.13 x64.")
    os.chdir(ROOT)
    subprocess.run(
        [
            sys.executable,
            "-m",
            "PyInstaller",
            "--clean",
            "--noconfirm",
            "--windowed",
            "--onedir",
            "--name",
            "Xbox360Monitor",
            "--icon",
            "ui/xbox360monitor.ico",
            "--add-data",
            "ui:ui",
            "--add-data",
            "titles.tsv:.",
            "--exclude-module",
            "PySide6.QtDBus",
            "--exclude-module",
            "PySide6.QtQml",
            "--exclude-module",
            "PySide6.QtQuick",
            "--exclude-module",
            "PySide6.QtWebEngineCore",
            "Xbox360.py",
        ],
        check=True,
    )
    folder = ROOT / "dist/Xbox360Monitor"
    for doc in ("README.md", "README.ru.md", "LICENSE"):
        shutil.copy2(doc, folder)
    shutil.copytree("aurora/XMStore", folder / "XMStore", dirs_exist_ok=True)
    subprocess.run(
        [str(folder / "Xbox360Monitor.exe"), "--smoke-test"],
        cwd=folder,
        env={**os.environ, "QT_QPA_PLATFORM": "offscreen"},
        timeout=75,
        check=True,
    )
    shutil.make_archive(
        str(ROOT / "dist/Xbox360Monitor-Windows-x64"), "zip", folder.parent, folder.name
    )


if __name__ == "__main__":
    main()
