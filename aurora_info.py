"""Read a small, allowlisted snapshot from Aurora. Never persist logs or INI data."""

import ftplib
import json
import re

from backups import DRIVE
from i18n import tr
from Xbox360 import connection, parse

VERSION = re.compile(
    r"(Dash|Skin|Plugin|Kernel|DashLaunch) version:\s*([0-9][0-9.a-zA-Z]{0,24}(?: Rev\d{1,10})?)",
    re.IGNORECASE,
)


def versions(data):
    result = {}
    for line in data.decode("utf-8-sig", "replace").splitlines():
        if "AuroraApp" not in line:
            continue
        try:
            row = json.loads(line)
        except (ValueError, RecursionError):
            continue
        if not isinstance(row, dict) or row.get("filter") != "AuroraApp":
            continue
        message = row.get("message")
        if isinstance(message, str) and (
            match := VERSION.fullmatch(message.strip(" *\t"))
        ):
            result[match[1].lower()] = match[2]
    return result


def launch_settings(data):
    result = {}
    section = ""
    for line in data.decode("utf-8-sig", "replace").splitlines():
        text = line.partition(";")[0].strip()
        if text.startswith("["):
            section = text.lower()
        key, sep, value = text.partition("=")
        if not sep or section != "[settings]":
            continue
        key, value = key.strip().lower(), value.strip().lower()
        if (
            key == "tempbcast"
            and value in ("true", "false")
            or key in ("temptime", "tempport")
            and re.fullmatch(r"[0-9]{1,5}", value)
        ):
            result[key] = value
    return result


def read_limited(ftp, directory, name, limit):
    buf = bytearray()

    def append(block):
        if len(buf) + len(block) > limit:
            raise ValueError(tr("Превышен лимит чтения технического файла."))
        buf.extend(block)

    try:
        ftp.cwd(directory)
        ftp.voidcmd("TYPE I")
        try:
            size = ftp.size(name)
        except ftplib.error_perm:
            size = None
        if size is not None and size > limit:
            return b""
        ftp.retrbinary("RETR " + name, append)
    except ftplib.error_perm:
        return b""
    return bytes(buf)


def read_specs(settings):
    with connection(settings) as ftp:
        lines = []
        ftp.retrlines("LIST", lines.append)
        drives = [n for n, folder, _ in parse(lines) if folder and DRIVE.fullmatch(n)]
        result = {"drives": ", ".join(drives)}
        result.update(
            versions(read_limited(ftp, "/Game/Data/Logs", "debug.log", 512 * 1024))
        )
        result.update(
            launch_settings(read_limited(ftp, "/Hdd1", "launch.ini", 64 * 1024))
        )
        return result
