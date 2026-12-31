"""One FTP profile per console. Only an opt-in marker and last IP go on disk."""

import json
import sys
from contextlib import contextmanager

import console_config as config
from i18n import tr


class ProfileError(Exception):
    pass


def vault():
    # Use only the OS vault, even when keyring has third-party fallback backends.
    if sys.platform == "win32":
        from keyring.backends.Windows import WinVaultKeyring

        return WinVaultKeyring()
    from keyring.backends.SecretService import Keyring

    return Keyring()


def marker(ip):
    return config.data_dir() / f"ftp-{config.address(ip)}.enabled"


def enabled(ip):
    try:
        return marker(ip).is_file()
    except (ValueError, OSError):
        return False


def service(ip):
    return f"Xbox360Monitor/FTP/{config.address(ip)}"


@contextmanager
def protect(message):
    # No backend-specific error payload (potentially containing credentials) in UI.
    try:
        yield
    except ProfileError:
        raise
    except Exception:  # noqa: BLE001 - OS and D-Bus errors vary by platform
        raise ProfileError(message) from None


def remember(settings):
    ip, port, user, password = settings
    with protect(
        tr(
            "Не удалось запомнить FTP. Проверь системное хранилище паролей и доступ к папке настроек."
        )
    ):
        ip = config.save_ip(ip)
        data = json.dumps([ip, port, user, password], ensure_ascii=False)
        vault().set_password(service(ip), "ftp", data)
        marker(ip).touch()


def restore(ip):
    with protect(
        tr(
            "Не удалось загрузить FTP. Разблокируй системное хранилище паролей или подключись вручную."
        )
    ):
        ip = config.address(ip)
        raw = vault().get_password(service(ip), "ftp")
        if raw is None:
            marker(ip).unlink(missing_ok=True)
            raise ProfileError(tr("В хранилище нет данных FTP. Подключись вручную."))
        values = json.loads(raw)
        if (
            not isinstance(values, list)
            or len(values) != 4
            or not all(
                isinstance(v, str) and v and not any(c in v for c in "\r\n\0")
                for v in values
            )
            or values[0] != ip
            or not 1 <= int(values[1]) <= 65535
        ):
            raise ValueError
        return tuple(values)


def forget(ip):
    with protect(
        tr("Не удалось удалить данные FTP. Проверь системное хранилище паролей.")
    ):
        store = vault()
        key = service(ip)
        if store.get_password(key, "ftp") is not None:
            store.delete_password(key, "ftp")
        marker(ip).unlink(missing_ok=True)
