"""Install per-user Cinnamon launchers for the current project checkout."""

import os
import platform
import shutil
import subprocess
from pathlib import Path
from tempfile import NamedTemporaryFile

ROOT = Path(__file__).resolve().parent
APP = "xbox360monitor"


def argument(value):
    # Exec is parsed by the desktop entry reader, without a shell.
    text = str(value).replace("%", "%%")
    for char in ("\\", '"', "$", "`"):
        text = text.replace(char, "\\" + char)
    return '"' + text.replace("\\", "\\\\") + '"'


def launcher(root):
    python = root / ".venv/bin/python"
    lib = root / ".venv/qt-runtime/usr/lib" / (platform.machine() + "-linux-gnu")
    command = [python, root / "Xbox360.py"]
    if lib.is_dir():
        command[:0] = ["/usr/bin/env", f"LD_LIBRARY_PATH={lib}"]
    return f"""[Desktop Entry]
Type=Application
Name=Xbox 360 Monitor
Comment=Температуры Xbox 360, библиотека игр и файлы Aurora
Exec={" ".join(map(argument, command))}
Path={str(root).replace(chr(92), chr(92) * 2)}
Icon={APP}
Terminal=false
StartupNotify=true
StartupWMClass={APP}
Categories=Utility;
Keywords=Xbox;Aurora;игры;температура;мониторинг;
"""


def install(path, data, mode):
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        staged = Path(tmp.name)
        try:
            tmp.write(data)
            tmp.close()
            staged.chmod(mode)
            staged.replace(path)
        finally:
            staged.unlink(missing_ok=True)


def main():
    if not os.access(ROOT / ".venv/bin/python", os.X_OK):
        raise SystemExit("Сначала подготовь окружение .venv по инструкции в README.")
    data = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share")
    desktop = Path(
        subprocess.check_output(["xdg-user-dir", "DESKTOP"], text=True).strip()
    )
    menu = data / "applications" / f"{APP}.desktop"
    entry = launcher(ROOT).encode()
    if shutil.which("desktop-file-validate"):
        with NamedTemporaryFile(suffix=".desktop") as check:
            check.write(entry)
            check.flush()
            subprocess.run(["desktop-file-validate", check.name], check=True)
    icon = ROOT / "ui" / f"{APP}.svg"
    theme = data / "icons/hicolor"
    install(theme / "scalable/apps" / icon.name, icon.read_bytes(), 0o644)
    if shutil.which("gtk-update-icon-cache"):
        subprocess.run(["gtk-update-icon-cache", "-ft", str(theme)], check=False)
    install(menu, entry, 0o644)
    print(menu)
    if desktop.is_absolute() and desktop != Path.home() and desktop.is_dir():
        shortcut = desktop / menu.name
        install(shortcut, entry, 0o755)
        if shutil.which("gio"):
            subprocess.run(
                ["gio", "set", str(shortcut), "metadata::trusted", "true"], check=False
            )
        print(shortcut)


if __name__ == "__main__":
    main()
