"""Load translations once, before importing modules that define UI labels."""

import json
import locale
import os
from pathlib import Path

CATALOG = Path(__file__).resolve().with_name("ui") / "en.catalog"
translations = {}


def preference():
    from console_config import data_dir

    return data_dir() / "language.txt"


def preferred_language():
    override = os.getenv("XM_LANGUAGE")
    if override in ("ru", "en"):
        return override
    try:
        saved = preference().read_text("ascii").strip()
        if saved in ("ru", "en"):
            return saved
    except (OSError, UnicodeError):
        pass
    return "ru" if (locale.getlocale()[0] or "").lower().startswith("ru") else "en"


def initialize():
    if preferred_language() == "en":
        translations.update(json.loads(CATALOG.read_text("utf-8")))
    else:
        translations.clear()


def other_language():
    return "ru" if translations else "en"


def save_language(language):
    if language not in ("ru", "en"):
        raise ValueError(language)
    path = preference()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(language, "ascii")


def tr(source, *args):
    message = translations.get(source, source)
    return message.format(*args) if args else message
