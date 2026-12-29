"""Local temperature and incident history, with Unix timestamps in seconds."""

import sqlite3

from console_config import data_dir
from diagnostics import DEFAULT_JUMP, DEFAULT_LIMIT, GAP
from XboxTemp import Telemetry, fan_target, metadata


def database_path():
    return data_dir() / "history.sqlite3"


class History:
    def __init__(self, path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path, timeout=0.25)
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS samples (
                ip TEXT NOT NULL, ts REAL NOT NULL,
                cpu REAL NOT NULL, gpu REAL NOT NULL,
                edram REAL NOT NULL, mobo REAL NOT NULL,
                packet_size INTEGER NOT NULL, smc BLOB NOT NULL
            );
            CREATE INDEX IF NOT EXISTS samples_time ON samples(ip, ts);
            CREATE TABLE IF NOT EXISTS library (
                ip TEXT NOT NULL, synced REAL NOT NULL, title_id TEXT NOT NULL,
                name TEXT, publisher TEXT, developer TEXT, released TEXT,
                description TEXT, entries INTEGER, discs TEXT,
                PRIMARY KEY(ip, title_id)
            ) WITHOUT ROWID;
            CREATE TABLE IF NOT EXISTS udp_details (
                ip TEXT NOT NULL, ts REAL NOT NULL, source_port INTEGER,
                module TEXT, media_id TEXT, power_code INTEGER,
                PRIMARY KEY(ip,ts)
            ) WITHOUT ROWID;
            CREATE TABLE IF NOT EXISTS incidents (ip TEXT NOT NULL, ts REAL NOT NULL);
            CREATE INDEX IF NOT EXISTS incidents_time ON incidents(ip, ts);
            CREATE TABLE IF NOT EXISTS cold_starts (
                ip TEXT NOT NULL, started REAL NOT NULL, PRIMARY KEY(ip,started)
            );
            CREATE TABLE IF NOT EXISTS thresholds (
                ip TEXT PRIMARY KEY, high INTEGER NOT NULL, jump INTEGER NOT NULL
            );
        """)
        if "started" not in {
            r[1] for r in self.db.execute("PRAGMA table_info(samples)")
        }:
            with self.db:
                self.db.execute("BEGIN")
                self.db.execute("ALTER TABLE samples ADD COLUMN started REAL")
                self.db.execute("ALTER TABLE samples ADD COLUMN title TEXT DEFAULT ''")
                self.db.execute(
                    "ALTER TABLE samples ADD COLUMN title_id TEXT DEFAULT ''"
                )
                self.db.execute(
                    "ALTER TABLE incidents ADD COLUMN detail TEXT DEFAULT ''"
                )
                self.db.execute(
                    """
                    WITH prev AS (
                        SELECT rowid AS id,ip,ts,lag(ts) OVER (PARTITION BY ip ORDER BY ts) AS last
                        FROM samples
                    ), groups_ AS (
                        SELECT id,max(CASE WHEN last IS NULL OR ts-last>? THEN ts END)
                          OVER (PARTITION BY ip ORDER BY ts) AS first FROM prev
                    )
                    UPDATE samples SET started=(SELECT first FROM groups_ WHERE id=samples.rowid)
                """,
                    (GAP,),
                )
                self.db.execute(
                    "CREATE INDEX samples_session ON samples(ip,started,ts)"
                )

    def thresholds(self, ip):
        return self.db.execute(
            "SELECT high,jump FROM thresholds WHERE ip=?", (ip,)
        ).fetchone() or (DEFAULT_LIMIT, DEFAULT_JUMP)

    def set_thresholds(self, ip, high, jump):
        with self.db:
            self.db.execute(
                "INSERT OR REPLACE INTO thresholds VALUES(?,?,?)", (ip, high, jump)
            )

    def save(
        self,
        ip,
        ts,
        values,
        data,
        started,
        title,
        title_id,
        alert,
        *,
        info=None,
        source_port=None,
    ):
        info = info or metadata(data)
        with self.db:
            self.db.execute(
                "INSERT INTO samples VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (ip, ts, *values, len(data), data[:16], started, title, title_id),
            )
            self.db.execute(
                "INSERT INTO udp_details VALUES (?,?,?,?,?,?)",
                (ip, ts, source_port, info.module, info.media_id, info.power_code),
            )
            if alert:
                self.db.execute("INSERT INTO incidents VALUES (?,?,?)", (ip, ts, alert))

    def mark(self, ip, ts):
        with self.db:
            self.db.execute("INSERT INTO incidents(ip,ts) VALUES (?,?)", (ip, ts))

    def events(self, ip):
        return self.db.execute(
            "SELECT ts,detail FROM incidents WHERE ip=? ORDER BY ts DESC LIMIT 200",
            (ip,),
        ).fetchall()

    def sessions(self, ip):
        return self.db.execute(
            """
          SELECT started,max(ts),count(*),max(cpu),max(gpu),max(edram),max(mobo),
                 group_concat(DISTINCT nullif(title,''))
          FROM samples WHERE ip=? GROUP BY started ORDER BY started DESC LIMIT 200
        """,
            (ip,),
        ).fetchall()

    def window(self, ip, start, end, *, include_fan=False):
        params = ip, start, end
        samples = self.db.execute(
            """
            SELECT ts,cpu,gpu,edram,mobo,smc FROM samples
            WHERE ip=? AND ts>=? AND ts<=? ORDER BY ts
        """,
            params,
        ).fetchall()
        marks = self.db.execute(
            """
            SELECT ts FROM incidents WHERE ip=? AND ts>=? AND ts<=? ORDER BY ts
        """,
            params,
        )
        rows = [(*r[:5], fan_target(r[5])) if include_fan else r[:5] for r in samples]
        return rows, [ts for (ts,) in marks]

    def cold_starts(self, ip):
        return {
            r[0]
            for r in self.db.execute(
                "SELECT started FROM cold_starts WHERE ip=?", (ip,)
            )
        }

    def set_cold(self, ip, started, cold):
        with self.db:
            self.db.execute(
                "INSERT OR IGNORE INTO cold_starts VALUES (?,?)"
                if cold
                else "DELETE FROM cold_starts WHERE ip=? AND started=?",
                (ip, started),
            )

    def first_minutes(self, ip, started):
        rows = self.db.execute(
            """
            SELECT ts,cpu,gpu,edram,mobo,smc FROM samples
            WHERE ip=? AND started=? AND ts BETWEEN ? AND ? ORDER BY ts
        """,
            (ip, started, started, started + 300),
        ).fetchall()
        return [(*r[:5], fan_target(r[5])) for r in rows]

    def startup_details(self, ip, started):
        row = self.db.execute(
            """SELECT module,media_id,power_code FROM udp_details
               WHERE ip=? AND ts=?""",
            (ip, started),
        ).fetchone()
        return (
            Telemetry(module=row[0], media_id=row[1], power_code=row[2])
            if row
            else Telemetry()
        )

    def close(self):
        self.db.close()
