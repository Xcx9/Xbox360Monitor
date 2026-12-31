"""Fixed Aurora SITE commands, Nova WebUI requests and optional XBDM button taps."""

import json
import re
import socket
import struct
from contextlib import closing
from datetime import datetime
from http.client import HTTPConnection
from io import BytesIO
from uuid import uuid4

from PIL import Image

from console_config import address
from console_scan import absolute, safe
from console_trash import recheck
from i18n import tr
from store_art import save
from Xbox360 import connection
from XboxTemp import TITLES

POWER = {
    "RESTART": tr("Перезапустить Aurora"),
    "REBOOT": tr("Перезагрузить Xbox"),
    "SHUTDOWN": tr("Выключить Xbox"),
}
BUTTONS = {
    "↑": 1,
    "↓": 2,
    "←": 4,
    "→": 8,
    "Start": 16,
    "Back": 32,
    "LB": 256,
    "RB": 512,
    "A": 4096,
    "B": 8192,
    "X": 16384,
    "Y": 32768,
}


def site(settings, command):
    if command not in POWER:
        raise ValueError(tr("Неизвестная команда."))
    with connection(settings) as ftp:
        ftp.voidcmd("SITE " + command)
    return tr("Aurora приняла команду · ") + POWER[command]


def request(ip, endpoint, fields=None, token=None, image=False):
    headers = {"Accept": "image/bmp" if image else "application/json, text/html"}
    if token:
        headers["Authorization"] = "Bearer " + token
    body = None
    if fields:
        boundary = uuid4().hex
        headers["Content-Type"] = "multipart/form-data; boundary=" + boundary
        body = "".join(
            f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'
            for k, v in fields.items()
        )
        body = (body + f"--{boundary}--\r\n").encode()
    with closing(HTTPConnection(address(ip), 9999, timeout=10)) as client:
        client.request("POST" if fields else "GET", endpoint, body, headers)
        reply = client.getresponse()
        if reply.status in (401, 403):
            raise ValueError(tr("Проверь логин и пароль Nova WebUI."))
        if endpoint == "/title/launch" and reply.status == 202:
            return tr("Nova приняла запрос запуска.")
        if reply.status != 200 or endpoint == "/title/launch":
            raise ValueError(tr("Nova · неожиданный ответ HTTP {0}", reply.status))
        limit = 16 * 1024**2 if image else 128 * 1024
        raw = reply.read(limit + 1)
        if len(raw) > limit:
            raise ValueError(tr("Слишком большой ответ Nova."))
        if image:
            return raw
        data = json.loads(raw)
        if not isinstance(data, dict):
            raise TypeError(tr("Неизвестный формат Nova."))
        return data


def authenticate(ip, login):
    user, password = login
    if not user or not password:
        raise ValueError(tr("Введи данные Nova WebUI в окне «Пульт»."))
    token = request(ip, "/authenticate", {"username": user, "password": password}).get(
        "token"
    )
    if not isinstance(token, str) or not re.fullmatch(r"[a-zA-Z0-9_.-]{1,4096}", token):
        raise ValueError(tr("Нет токена Nova."))
    return token


def running(ip, login, include_path=False):
    title = request(ip, "/title", token=authenticate(ip, login))
    key = str(title.get("titleid", "")).upper().removeprefix("0X")
    media = str(title.get("mediaid", "")).upper().removeprefix("0X")
    exe = str(title.get("path", "")).split(chr(92))[-1]
    text = f"{TITLES.get(key, exe or tr('Приложение'))} · {key} · Media ID {media} · TU {title.get('tuver', '—')}"

    return (text, title.get("path")) if include_path else text


def aurora_path(path):
    if not isinstance(path, str) or not re.fullmatch(
        r"\\Device\\(?:Harddisk0\\Partition1|Mass[0-2])(?:\\[^\\]+)*\\Aurora\.xex",
        path,
        re.IGNORECASE,
    ):
        return None
    parts = path.split(chr(92))[1:]
    for part in parts:
        safe(part)
    return path


def home(ip, login, path):
    if not aurora_path(path):
        raise ValueError(tr("Сначала определи путь Aurora через Nova."))
    folder, exe = path.rsplit(chr(92), 1)
    return request(
        ip,
        "/title/launch",
        {"exec": exe, "path": folder, "type": 0},
        authenticate(ip, login),
    )


def capture(ip, login, folder):
    token = authenticate(ip, login)
    name = request(ip, "/screencapture/meta", token=token).get("filename")
    if not isinstance(name, str) or not re.fullmatch(r"[0-9a-fA-F]{8}\d{17}", name):
        raise ValueError(tr("Неизвестное имя скриншота Nova."))
    data = request(ip, "/image/screencapture?uuid=" + name, token=token, image=True)
    with Image.open(BytesIO(data), formats=("BMP",)) as img:
        if img.width > 4096 or img.height > 4096:
            raise ValueError(tr("Слишком большой кадр Nova."))
        out = BytesIO()
        img.save(out, "PNG")
    path = folder / datetime.now().strftime("Xbox-%Y%m%d-%H%M%S-%f.png")
    save(path, out.getvalue())
    return tr("Скриншот сохранён · ") + str(path)


def launch(settings, item, login):
    if item.issue or item.kind not in ("XEX", "GOD", "XBLA") or not item.launch:
        raise ValueError(tr("Выбери игру без ошибок структуры."))
    parts = (*item.folder, *item.launch.split("/"))
    with connection(settings) as ftp:
        recheck(ftp, settings, item)
        if item.kind == "XEX":
            ftp.voidcmd("SITE LAUNCH " + absolute(parts).lstrip("/"))
            return tr("Aurora приняла запрос запуска XEX.")
    drive = parts[0].lower()
    device = "Harddisk0\\Partition1" if drive == "hdd1" else "Mass" + drive[-1]
    path = chr(92).join(("", "Device", device, *parts[1:-1]))
    return request(
        settings[0],
        "/title/launch",
        {"exec": parts[-1], "path": path, "type": 2},
        authenticate(settings[0], login),
    )


def tap(ip, button):
    """Send a single digital press on user 0, releasing the physical pad in finally."""
    mask = BUTTONS[button]
    with (
        socket.create_connection((address(ip), 730), timeout=3) as sock,
        sock.makefile("rb") as reader,
    ):

        def command(line="", code=b"200"):
            if line:
                sock.sendall(("autoinput user=0 " + line + "\r\n").encode("ascii"))
            if not reader.readline(1024).startswith(code + b"-"):
                raise ValueError(
                    tr("XBDM не подтвердил ввод. Проверь поддержку autoinput.")
                )

        command(code=b"201")
        command("bind queuelen=1")
        try:
            command("queuepackets count=1 timearray countarray", b"204")
            sock.sendall(struct.pack("<H12xII2x", mask, 1, 1))
            command()
        finally:
            command("unbind")
    return "XBDM · " + button
