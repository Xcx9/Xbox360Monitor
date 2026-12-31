"""Windows-only enumeration of mounted USB FAT32 volumes. No formatting or mounting."""

import ctypes
import json
import os
import re
import subprocess
from ctypes import wintypes
from pathlib import Path

from i18n import tr

QUERY = """
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
Get-Disk | Where-Object {
    $_.BusType -eq 'USB' -and !$_.IsOffline -and !$_.IsReadOnly -and !$_.IsBoot -and !$_.IsSystem
} | ForEach-Object {
    $model = $_.FriendlyName
    $_ | Get-Partition | Where-Object {$_.DriveLetter -and !$_.IsReadOnly} | ForEach-Object {
        [pscustomobject]@{Letter=[string]$_.DriveLetter; Model=$model}
    }
} | ConvertTo-Json -Compress
"""


def serial(root):
    number = wintypes.DWORD()
    flags = wintypes.DWORD()
    name = ctypes.create_unicode_buffer(32)
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    if not kernel.GetVolumeInformationW(
        str(root),
        None,
        0,
        ctypes.byref(number),
        None,
        ctypes.byref(flags),
        name,
        len(name),
    ):
        raise ctypes.WinError(ctypes.get_last_error())
    if name.value.upper() != "FAT32" or flags.value & 0x80000:
        raise ValueError(tr("Нужен доступный для записи том FAT32"))
    return f"{number.value:08X}"


def space(root):
    values = [wintypes.DWORD() for _ in range(4)]
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    if not kernel.GetDiskFreeSpaceW(
        Path(root).anchor, *(ctypes.byref(v) for v in values)
    ):
        raise ctypes.WinError(ctypes.get_last_error())
    return values[0].value * values[1].value


def disks():
    exe = (
        Path(os.environ["SystemRoot"])
        / "System32/WindowsPowerShell/v1.0/powershell.exe"
    )
    output = subprocess.check_output(
        [str(exe), "-NoProfile", "-NonInteractive", "-Command", QUERY],
        timeout=30,
        encoding="utf-8-sig",
        creationflags=subprocess.CREATE_NO_WINDOW,
    )
    items = json.loads(output) if output.strip() else []
    for row in items if isinstance(items, list) else [items]:
        if not re.fullmatch("[A-Za-z]", row["Letter"]):
            continue
        root = Path(row["Letter"] + ":/")
        try:
            yield root, root.stat().st_dev, serial(root), row["Model"] or "USB"
        except (ValueError, OSError):
            continue
