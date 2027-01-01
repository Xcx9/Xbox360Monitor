"""Xbox 360 Monitor. Read-only Aurora FTP client and GUI entry point."""

import argparse
import ftplib
import re
import sys
from contextlib import contextmanager
from pathlib import Path
from tempfile import NamedTemporaryFile

from console_config import address
from i18n import initialize, tr

DEFAULT = ("127.0.0.1", "21", "", "")

FTP_ERRORS = ftplib.all_errors + (ValueError,)


def load_settings(path):
    """Read an explicitly selected local file without logging its contents."""
    settings = {}
    for line in Path(path).read_text(encoding="utf-8-sig").splitlines():
        key, sep, value = line.partition(":")
        if sep:
            settings[key.strip().lower()] = value.strip()
    keys = ("ip", "port", "login", "password")
    if not all(settings.get(key) for key in keys):
        raise ValueError(tr("Нужны строки IP, Port, Login и Password с двоеточием."))
    return tuple(settings[key] for key in keys)


def parse(lines):
    rows = []
    for line in lines:
        parts = line.split(None, 8)
        if len(parts) == 9 and line[0] in "d-l":
            name, folder, size = parts[8], line.startswith("d"), parts[4]
        else:
            m = re.match(r"^\S+\s+\S+\s+(<DIR>|\d+)\s+(.+)$", line, re.IGNORECASE)
            if m:
                size, name = m.groups()
                folder = size.upper() == "<DIR>"
            elif line.startswith("total "):
                continue
            else:
                name, folder, size = line, True, ""
        name = name.rstrip("/").split("/")[-1]
        if name not in ("", ".", "..") and not any(c in name for c in "\r\n\0"):
            rows.append((name, folder, "" if folder else size))
    return sorted(rows, key=lambda x: (not x[1], x[0].lower()))


@contextmanager
def connection(settings):
    host, port, user, password = settings
    addr = address(host)
    if not 1 <= int(port) <= 65535 or not user or not password:
        raise ValueError(tr("Укажи порт от 1 до 65535, логин и пароль."))
    with ftplib.FTP() as ftp:
        ftp.connect(str(addr), int(port), timeout=8)
        ftp.login(user, password)
        yield ftp


def validate_parts(parts):
    for part in parts:
        if part in ("", ".", "..") or any(c in part for c in "/\\\r\n\0"):
            raise ValueError(tr("Недопустимое имя файла или папки."))


def request(settings, path, download=None):
    validate_parts((*path, download[0]) if download else path)
    with connection(settings) as ftp:
        for part in path:
            ftp.cwd(part)
        if download:
            name, dest = download
            dest = Path(dest)
            with NamedTemporaryFile(dir=dest.parent, delete=False) as tmp:
                local = Path(tmp.name)
            try:
                with local.open("wb") as out:
                    ftp.retrbinary("RETR " + name, out.write)
                local.replace(dest)
            finally:
                local.unlink(missing_ok=True)
            return str(dest)
        lines = []
        ftp.retrlines("LIST", lines.append)
        return parse(lines)


def explain(e):
    if isinstance(e, ftplib.error_perm) and str(e).startswith("530"):
        return tr(
            "530 · Проверь логин и пароль в Aurora → START → Модули → FTP Server."
        )
    if isinstance(e, TimeoutError):
        return tr(
            "Истекло время ожидания. Проверь, открыта ли Aurora и доступен ли её FTP Server."
        )
    if isinstance(e, (OSError, EOFError)):
        return tr(
            "Проверь IP в BACK, общую сеть и FTP Server в START → Модули. "
        ) + str(e)
    return str(e)


def run():
    initialize()
    parser = argparse.ArgumentParser(description="Xbox 360 Monitor")
    appearance = parser.add_mutually_exclusive_group()
    appearance.add_argument(
        "--live", action="store_true", help=tr("открыть живые фоны Aurora")
    )
    appearance.add_argument(
        "--backgrounds", action="store_true", help=tr("открыть каталог фонов Aurora")
    )
    appearance.add_argument(
        "--themes", action="store_true", help=tr("открыть каталог тем Aurora")
    )
    parser.add_argument(
        "--store",
        action="store_true",
        help=tr("открыть магазин и запустить раздачу выбранных пакетов GOD для Xbox"),
    )
    parser.add_argument(
        "--udp-only",
        action="store_true",
        help=tr("только приём UDP без FTP и загрузки обложек"),
    )
    parser.add_argument(
        "--test",
        action="store_true",
        help=tr("проверить FTP и вывести корневой каталог"),
    )
    parser.add_argument(
        "--ftp-config", type=Path, help=tr("локальный файл с параметрами FTP")
    )
    parser.add_argument("--smoke-test", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--expect-version", help=argparse.SUPPRESS)
    args = parser.parse_args()
    from monitor_updates import VERSION, redirect

    if args.expect_version and args.expect_version != VERSION:
        return 1
    if args.smoke_test:
        from monitor import smoke_test

        return smoke_test()
    if (args.themes or args.backgrounds or args.live) and (
        args.udp_only or args.test or args.store
    ):
        parser.error(
            tr(
                "--themes, --live и --backgrounds несовместимы с --udp-only, --test и --store"
            )
        )
    if args.store and (args.test or args.udp_only):
        parser.error(tr("--store несовместим с --test и --udp-only"))
    if args.udp_only and (args.test or args.ftp_config):
        parser.error(tr("--udp-only несовместим с параметрами FTP"))
    settings = load_settings(args.ftp_config) if args.ftp_config else DEFAULT
    if args.test:
        if not args.ftp_config:
            parser.error(tr("--test требует --ftp-config"))
        for row in request(settings, ()):
            print(row[0])
        return 0
    if not args.udp_only and redirect(sys.argv[1:]):
        return 0
    from monitor import main

    return main(
        settings,
        udp_only=args.udp_only,
        start_store=args.store,
        start_themes=args.themes,
        start_backgrounds=args.backgrounds,
        start_live=args.live,
    )


if __name__ == "__main__":
    try:
        sys.exit(run())
    except FTP_ERRORS as error:
        sys.exit(explain(error))
