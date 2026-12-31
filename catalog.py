"""Read Aurora's ContentItems into a separate per-console local snapshot."""

import re
import sqlite3
import time
from contextlib import closing, contextmanager
from dataclasses import astuple, dataclass

from aurora_info import read_limited
from i18n import tr
from Xbox360 import connection
from XboxTemp import TITLES

MAX_DB = 32 * 1024 * 1024
MAX_ROWS = 10000


@dataclass(frozen=True)
class Game:
    key: str
    name: str
    publisher: str
    developer: str
    released: str
    description: str
    entries: int
    discs: str


@contextmanager
def catalog_db(data):
    if not data.startswith(b"SQLite format 3\0") or len(data) > MAX_DB:
        raise ValueError(tr("Нет читаемой базы Aurora content.db."))
    with closing(sqlite3.connect(":memory:")) as db:
        db.deserialize(data)
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("PRAGMA query_only=ON")
        db.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, 2 * 1024 * 1024)
        deadline = time.monotonic() + 5
        db.set_progress_handler(lambda: int(time.monotonic() > deadline), 10000)
        if not db.execute(
            "SELECT 1 FROM sqlite_schema WHERE name='ContentItems' AND type='table'"
        ).fetchone():
            raise ValueError(tr("В базе Aurora нет таблицы ContentItems."))
        if db.execute("PRAGMA quick_check(1)").fetchone() != ("ok",):
            raise ValueError(tr("Копия content.db повреждена. Повтори чтение."))
        yield db


def parse_catalog(data):
    with catalog_db(data) as db:
        rows = db.execute(
            """SELECT TitleId,TitleName, Publisher,Developer,ReleaseDate,Description,
                             DiscNum,DiscsInSet FROM ContentItems ORDER BY Id LIMIT ?""",
            (MAX_ROWS + 1,),
        )
        games = {}
        for index, (title, *fields, disc, total) in enumerate(rows):
            if index >= MAX_ROWS:
                raise ValueError(tr("Слишком много записей в каталоге Aurora."))
            if not isinstance(title, int) or not -2147483648 <= title <= 4294967295:
                continue
            key = f"{title & 0xFFFFFFFF:08X}"
            if key in ("00000000", "FFFFFFFF", "FFFE07D1"):
                continue
            values = [
                v.strip()[:limit] if isinstance(v, str) else ""
                for v, limit in zip(fields, (180, 180, 180, 40, 4000))
            ]
            if (
                isinstance(disc, int)
                and isinstance(total, int)
                and 1 <= disc <= total <= 99
                and total > 1
            ):
                values[0] = re.sub(
                    r"\s+(?:disc|disk|диск)\s*" + str(disc) + r"$",
                    "",
                    values[0],
                    flags=re.IGNORECASE,
                )
            previous = games.get(key)
            numbers = set()
            if previous:
                values = [a or b for a, b in zip(astuple(previous)[1:6], values)]
                if previous.discs:
                    numbers.update(map(int, previous.discs.split(", ")))
            if isinstance(disc, int) and 1 <= disc <= 99:
                numbers.add(disc)
            games[key] = Game(
                key,
                *values,
                previous.entries + 1 if previous else 1,
                ", ".join(map(str, sorted(numbers))),
            )
        if not games:
            raise ValueError(tr("Каталог пуст. Предыдущий список сохранён."))
        return [
            g if g.name else Game(g.key, TITLES.get(g.key, g.key), *astuple(g)[2:])
            for g in games.values()
        ]


def read_catalog(settings):
    with connection(settings) as ftp:
        data = read_limited(ftp, "/Game/Data/Databases", "content.db", MAX_DB)
    try:
        return parse_catalog(data)
    except sqlite3.Error as exc:
        raise ValueError(
            tr(
                "Не удалось прочитать базу Aurora. Повтори после завершения сканирования игр."
            )
        ) from exc


def save_catalog(db, ip, games):
    if not games:
        raise ValueError(tr("Каталог пуст."))
    now = time.time()
    with db:
        db.execute("DELETE FROM library WHERE ip=?", (ip,))
        db.executemany(
            "INSERT INTO library VALUES(?,?,?,?,?,?,?,?,?,?)",
            [(ip, now, *astuple(game)) for game in games],
        )
    return now


def load_catalog(db, ip):
    rows = db.execute(
        """SELECT synced,title_id,name,publisher,developer,released,description,entries,discs
                        FROM library WHERE ip=? ORDER BY name COLLATE NOCASE""",
        (ip,),
    ).fetchall()
    return [Game(*row[1:]) for row in rows], rows[0][0] if rows else None
