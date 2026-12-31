"""Non-secret, per-user preferences shared by the GUI and CLI."""

import json
import os
import sys
from ipaddress import IPv4Address, IPv4Network
from pathlib import Path

from i18n import tr

LAN = tuple(
    map(IPv4Network, ("192.168.0.0/16", "10.0.0.0/8", "172.16.0.0/12", "127.0.0.0/8"))
)


def data_dir():
    if sys.platform == "win32":
        root = os.environ.get("LOCALAPPDATA") or Path.home() / "AppData/Local"
    else:
        root = os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share"
    return Path(root) / "Xbox360Monitor"


def address(text):
    ip = IPv4Address(text.strip())
    if not any(ip in net for net in LAN):
        raise ValueError(tr("Укажи локальный IPv4 Xbox."))
    return str(ip)


def saved_ip():
    try:
        return address((data_dir() / "console-ip.txt").read_text("ascii"))
    except (OSError, ValueError):
        return None


def save_ip(text):
    ip = address(text)
    folder = data_dir()
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "console-ip.txt").write_text(ip, encoding="ascii")
    return ip


def saved_port():
    try:
        port = int((data_dir() / "udp-port.txt").read_text("ascii"))
        if 1 <= port <= 65535:
            return port
    except (OSError, ValueError):
        pass
    return 7030


def save_udp(text, port):
    ip = address(text)
    if not 1 <= port <= 65535:
        raise ValueError(tr("Нужен порт от 1 до 65535."))
    folder = data_dir()
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "udp-port.txt").write_text(str(port), encoding="ascii")
    save_ip(ip)
    return ip, port


def profile(ip):
    try:
        path = data_dir() / f"console-{address(ip)}.json"
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return {
                k: v[:64]
                for k, v in data.items()
                if isinstance(v, str) and v.isprintable() and "<" not in v
            }
    except (OSError, ValueError, RecursionError):
        pass
    return {}
