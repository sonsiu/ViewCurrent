"""SQLite schema and UTC timestamp helpers for the collector."""

from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
import sqlite3


REPO_ROOT = Path(__file__).resolve().parents[1]
DB_PATH = REPO_ROOT / "data" / "viewcurrent.sqlite"
RETENTION = timedelta(days=30)

SCHEMA = """
CREATE TABLE IF NOT EXISTS channel (
    id TEXT PRIMARY KEY,
    title TEXT,
    subscriber_count INTEGER,
    hidden_subs INTEGER,
    uploads_playlist_id TEXT,
    market TEXT NOT NULL,
    first_seen TEXT NOT NULL,
    seen_count INTEGER NOT NULL DEFAULT 0,
    tracked INTEGER NOT NULL DEFAULT 0,
    fetched_at TEXT NOT NULL,
    country TEXT,
    own INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS video (
    id TEXT PRIMARY KEY,
    channel_id TEXT NOT NULL,
    market TEXT NOT NULL,
    title TEXT,
    tags_json TEXT,
    published_at TEXT NOT NULL,
    duration_s NUMERIC,
    category_id TEXT,
    topic_categories_json TEXT,
    live_content TEXT,
    embed_w INTEGER,
    embed_h INTEGER,
    is_short INTEGER,
    fetched_at TEXT NOT NULL,
    default_audio_language TEXT,
    default_language TEXT,
    lang_match INTEGER
);
CREATE INDEX IF NOT EXISTS video_published_at ON video(published_at);
CREATE INDEX IF NOT EXISTS video_channel_id ON video(channel_id);
CREATE TABLE IF NOT EXISTS snapshot (
    video_id TEXT NOT NULL REFERENCES video(id) ON DELETE CASCADE,
    ts TEXT NOT NULL,
    views INTEGER,
    likes INTEGER,
    comments INTEGER,
    PRIMARY KEY (video_id, ts)
);
CREATE INDEX IF NOT EXISTS snapshot_ts ON snapshot(ts);
CREATE TABLE IF NOT EXISTS collection_run (
    id INTEGER PRIMARY KEY,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    quota_day TEXT NOT NULL,
    search_calls INTEGER NOT NULL DEFAULT 0,
    units INTEGER NOT NULL DEFAULT 0,
    gaps_note TEXT,
    errors TEXT,
    search_exhausted INTEGER NOT NULL DEFAULT 0,
    purge_json TEXT
);
CREATE INDEX IF NOT EXISTS collection_run_quota_day ON collection_run(quota_day);
CREATE INDEX IF NOT EXISTS collection_run_started ON collection_run(started_at);
CREATE TABLE IF NOT EXISTS market_day (
    quota_day TEXT NOT NULL,
    market TEXT NOT NULL,
    categories_json TEXT,
    search_calls INTEGER NOT NULL DEFAULT 0,
    search_state_json TEXT NOT NULL DEFAULT '{}',
    PRIMARY KEY (quota_day, market)
);
CREATE TABLE IF NOT EXISTS channel_day (
    quota_day TEXT NOT NULL,
    channel_id TEXT NOT NULL,
    uploads_checked INTEGER NOT NULL DEFAULT 0,
    refreshed INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (quota_day, channel_id)
);
"""


def timestamp(value):
    return value.astimezone(UTC).isoformat(timespec="microseconds")


def normalize_timestamp(value):
    return timestamp(datetime.fromisoformat(value))


def connect(path=DB_PATH):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(path, timeout=60)
    connection.row_factory = sqlite3.Row
    try:
        connection.execute("PRAGMA journal_mode = WAL")
        connection.execute("PRAGMA foreign_keys = ON")
        connection.executescript(SCHEMA)
        with write_batch(connection):
            migrations = {
                "channel": {"country": "TEXT", "own": "INTEGER NOT NULL DEFAULT 0"},
                "market_day": {"search_state_json": "TEXT NOT NULL DEFAULT '{}'"},
                "collection_run": {
                    "search_exhausted": "INTEGER NOT NULL DEFAULT 0",
                    "purge_json": "TEXT",
                },
                "video": {
                    "default_audio_language": "TEXT",
                    "default_language": "TEXT",
                    "lang_match": "INTEGER",
                },
            }
            for table, additions in migrations.items():
                columns = {column["name"] for column in connection.execute(f"PRAGMA table_info({table})")}
                for name, definition in additions.items():
                    if name not in columns:
                        connection.execute(f"ALTER TABLE {table} ADD COLUMN {name} {definition}")
    except BaseException:
        connection.close()
        raise
    return connection


@contextmanager
def write_batch(connection):
    with connection:
        connection.execute("BEGIN IMMEDIATE")
        yield


def daily_usage(connection, quota_day):
    return connection.execute(
        """SELECT COALESCE(SUM(search_calls), 0) AS search_calls,
                  COALESCE(SUM(units), 0) AS units
           FROM collection_run WHERE quota_day = ?""",
        (quota_day,),
    ).fetchone()


def search_quota_exhausted(connection, quota_day):
    return connection.execute(
        "SELECT 1 FROM collection_run WHERE quota_day = ? AND search_exhausted = 1 LIMIT 1",
        (quota_day,),
    ).fetchone() is not None
