"""Tiny database layer. SQLite for local runs, Postgres (e.g. Supabase) when DATABASE_URL is set.

Timestamps are stored as UTC epoch seconds (floats), which behave the same in both databases.
SQL is written once with '?' placeholders and converted to '%s' for Postgres.
"""
import os
import sqlite3
import threading
import time
from contextlib import contextmanager

from . import config

IS_PG = config.DATABASE_URL.startswith(("postgres://", "postgresql://"))
_lock = threading.Lock()

SCHEMA = [
    """CREATE TABLE IF NOT EXISTS readings (
        node_id TEXT NOT NULL,
        ts DOUBLE PRECISION NOT NULL,
        temp DOUBLE PRECISION NOT NULL,
        rh DOUBLE PRECISION NOT NULL,
        dew_point DOUBLE PRECISION,
        rssi INTEGER,
        PRIMARY KEY (node_id, ts)
    )""",
    "CREATE INDEX IF NOT EXISTS idx_readings_ts ON readings (ts)",
    """CREATE TABLE IF NOT EXISTS weather (
        ts DOUBLE PRECISION PRIMARY KEY,
        temp DOUBLE PRECISION,
        rh DOUBLE PRECISION
    )""",
]

# Columns added later (greenhouse sensors/actuators). Added automatically to existing databases.
NEW_COLUMNS = [
    ("gas", "INTEGER"),        # MQ-2 level above clean-air baseline
    ("fan_cool", "INTEGER"),   # 1 = big cooling fan on
    ("fan_exh", "INTEGER"),    # 1 = small exhaust fan on
    ("fire", "INTEGER"),       # 1 = fire alert active on the node
]


@contextmanager
def _connect():
    if IS_PG:
        import psycopg2
        import psycopg2.extras
        c = psycopg2.connect(config.DATABASE_URL, connect_timeout=10,
                             cursor_factory=psycopg2.extras.RealDictCursor)
        try:
            yield c
            c.commit()
        except Exception:
            c.rollback()
            raise
        finally:
            c.close()
    else:
        path = config.DB_PATH
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        with _lock:
            c = sqlite3.connect(path, timeout=10)
            c.row_factory = sqlite3.Row
            try:
                yield c
                c.commit()
            except Exception:
                c.rollback()
                raise
            finally:
                c.close()


def _sql(sql):
    return sql.replace("?", "%s") if IS_PG else sql


def query(sql, params=()):
    with _connect() as c:
        cur = c.cursor()
        cur.execute(_sql(sql), params)
        return [dict(r) for r in cur.fetchall()]


def execute(sql, params=()):
    with _connect() as c:
        cur = c.cursor()
        cur.execute(_sql(sql), params)
        return cur.rowcount


def _migrate():
    """Add the new columns if the table was created before they existed."""
    if IS_PG:
        for name, typ in NEW_COLUMNS:
            execute(f"ALTER TABLE readings ADD COLUMN IF NOT EXISTS {name} {typ}")
    else:
        have = {r["name"] for r in query("PRAGMA table_info(readings)")}
        for name, typ in NEW_COLUMNS:
            if name not in have:
                execute(f"ALTER TABLE readings ADD COLUMN {name} {typ}")


def init_db():
    for stmt in SCHEMA:
        execute(stmt)
    _migrate()


# ---- readings -------------------------------------------------------------------------------
def insert_reading(node_id, ts, temp, rh, dew_point, rssi=None,
                   gas=None, fan_cool=None, fan_exh=None, fire=None):
    return execute(
        "INSERT INTO readings (node_id, ts, temp, rh, dew_point, rssi, gas, fan_cool, fan_exh, fire) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
        "ON CONFLICT (node_id, ts) DO NOTHING",
        (node_id, ts, temp, rh, dew_point, rssi, gas, fan_cool, fan_exh, fire),
    )


def latest_reading(node_id=None):
    if node_id:
        rows = query("SELECT * FROM readings WHERE node_id = ? ORDER BY ts DESC LIMIT 1", (node_id,))
    else:
        rows = query("SELECT * FROM readings ORDER BY ts DESC LIMIT 1")
    return rows[0] if rows else None


def readings_since(node_id, since_ts, limit=20000):
    return query(
        "SELECT * FROM readings WHERE node_id = ? AND ts >= ? ORDER BY ts ASC LIMIT ?",
        (node_id, since_ts, limit),
    )


def last_n(node_id, n=15):
    rows = query("SELECT * FROM readings WHERE node_id = ? ORDER BY ts DESC LIMIT ?", (node_id, n))
    return rows


def count_readings():
    return query("SELECT COUNT(*) AS n FROM readings")[0]["n"]


def prune(retention_days):
    cutoff = time.time() - retention_days * 86400
    execute("DELETE FROM readings WHERE ts < ?", (cutoff,))
    execute("DELETE FROM weather WHERE ts < ?", (cutoff,))


# ---- weather --------------------------------------------------------------------------------
def insert_weather(ts, temp, rh):
    return execute(
        "INSERT INTO weather (ts, temp, rh) VALUES (?, ?, ?) ON CONFLICT (ts) DO NOTHING",
        (ts, temp, rh),
    )


def weather_since(since_ts):
    return query("SELECT * FROM weather WHERE ts >= ? ORDER BY ts ASC", (since_ts,))
