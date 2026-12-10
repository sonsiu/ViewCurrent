"""Own-channel ramp and gain fixtures; never call external services."""

from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
import sqlite3
import unittest

from collector import db, own_channel


class OwnChannelTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "stats.sqlite"
        self.connection = db.connect(self.path)
        self.addCleanup(self.connection.close)
        self.now = datetime(2026, 12, 10, 12, tzinfo=UTC)
        self.config = {"own_channel": {"channel": "UCown", "market": "US"}}
        self.connection.execute(
            "INSERT INTO channel (id, title, market, first_seen, fetched_at, own, hidden_subs, subscriber_count) "
            "VALUES ('UCown', 'Own', 'US', ?, ?, 1, 1, 100)",
            (db.timestamp(self.now), db.timestamp(self.now)),
        )
        self.connection.commit()

    def upload(self, identity, published, short=0):
        self.connection.execute(
            "INSERT INTO video (id, channel_id, market, title, published_at, fetched_at, is_short) "
            "VALUES (?, 'UCown', 'US', ?, ?, ?, ?)",
            (identity, identity, db.timestamp(published), db.timestamp(self.now), short),
        )
        self.connection.commit()

    def results(self):
        return own_channel.results(self.path, self.config, self.now, local_tz=UTC)

    def test_three_complete_weeks_eligible_and_gain_math(self):
        for week in range(1, 4):
            monday = datetime(2026, 12, 7, tzinfo=UTC) - timedelta(weeks=week)
            for day in (0, 3):
                self.upload(f"w{week}-{day}", monday + timedelta(days=day))
        self.upload("latest", self.now - timedelta(hours=4))
        self.connection.execute("INSERT INTO snapshot (video_id, ts, views) VALUES ('latest', ?, 37)",
                                (db.timestamp(self.now),))
        self.connection.commit()
        result = self.results()
        self.assertEqual(result["status"], "ok")
        self.assertIsNone(result["channel"]["subscribers"])
        self.assertEqual(result["ramp"]["consecutive_weeks_at_2plus"], 3)
        self.assertTrue(result["ramp"]["eligible"])
        self.assertEqual([week["long_uploads"] for week in result["weeks"]], [2, 2, 2, 1])
        self.assertEqual([week["complete"] for week in result["weeks"]], [True, True, True, False])
        self.assertEqual(result["videos"][0]["gain"], {"24h": 37, "7d": 37})
        facts = own_channel.ramp_facts(result)
        self.assertIn("| Week start | Complete | Long-form | Shorts |", facts)
        self.assertIn("eligible: true", facts)

    def test_two_weeks_short_unknown_and_insufficient_gain(self):
        for week in range(1, 3):
            monday = datetime(2026, 12, 7, tzinfo=UTC) - timedelta(weeks=week)
            for day in (0, 3):
                self.upload(f"w{week}-{day}", monday + timedelta(days=day))
        third = datetime(2026, 11, 16, tzinfo=UTC)
        self.upload("one-long", third)
        self.upload("short", third + timedelta(days=1), 1)
        self.upload("unknown", third + timedelta(days=2), None)
        self.connection.execute("INSERT INTO snapshot (video_id, ts, views) VALUES ('one-long', ?, 99)",
                                (db.timestamp(self.now),))
        self.connection.commit()
        result = self.results()
        self.assertEqual(result["ramp"]["consecutive_weeks_at_2plus"], 2)
        self.assertFalse(result["ramp"]["eligible"])
        self.assertEqual(result["weeks"][0]["long_uploads"], 1)
        self.assertEqual(result["weeks"][0]["short_uploads"], 1)
        self.assertNotIn("unknown", [video["id"] for video in result["videos"]])
        video = next(video for video in result["videos"] if video["id"] == "one-long")
        self.assertEqual(video["gain"], {"24h": None, "7d": None})

    def test_missing_config_and_unresolved_channel(self):
        for config in ({}, {"own_channel": None}):
            result = own_channel.results(self.path, config, self.now)
            self.assertEqual(result["status"], "not_configured")
            self.assertEqual(result["weeks"], [])
        self.connection.execute("UPDATE channel SET own = 0")
        self.connection.commit()
        self.assertEqual(self.results()["status"], "not_found")

    def test_four_week_streak_counted_before_display_limit(self):
        # On Monday, four full weeks still fit inside the 30-day retention.
        self.now = datetime(2026, 12, 7, 12, tzinfo=UTC)
        for week in range(1, 5):
            monday = datetime(2026, 12, 7, tzinfo=UTC) - timedelta(weeks=week)
            for day in (0, 3):
                self.upload(f"w{week}-{day}", monday + timedelta(days=day))
        for number in range(35):
            self.upload(f"new-{number}", self.now - timedelta(minutes=number))
        result = self.results()
        self.assertEqual(result["ramp"]["consecutive_weeks_at_2plus"], 4)
        self.assertEqual(len(result["weeks"]), 4)
        self.assertEqual(len(result["videos"]), 30)

    def test_local_monday_boundary_and_nearest_snapshot_tolerances(self):
        tz = timezone(timedelta(hours=7), "Asia/Saigon")
        self.now = datetime(2026, 12, 7, 1, tzinfo=tz)
        self.upload("monday", self.now - timedelta(minutes=30))
        self.upload("sunday", self.now - timedelta(hours=2))
        self.upload("older", self.now - timedelta(days=10))
        self.connection.executemany("INSERT INTO snapshot (video_id, ts, views) VALUES ('older', ?, ?)", [
            (db.timestamp(self.now - timedelta(days=7, hours=11)), 100),
            (db.timestamp(self.now - timedelta(hours=25)), 200),
            (db.timestamp(self.now), 250),
        ])
        self.connection.commit()
        result = own_channel.results(self.path, self.config, self.now, local_tz=tz)
        self.assertEqual(result["timezone"], "Asia/Saigon")
        self.assertEqual(result["weeks"][-1]["week_start"], "2026-12-07")
        self.assertEqual(result["weeks"][-1]["long_uploads"], 1)
        self.assertEqual(result["weeks"][-2]["long_uploads"], 1)
        older = next(video for video in result["videos"] if video["id"] == "older")
        self.assertEqual(older["gain"], {"24h": 50, "7d": 150})

    def test_partly_retained_complete_week_with_two_uploads_counts(self):
        for week in range(1, 5):
            monday = datetime(2026, 12, 7, tzinfo=UTC) - timedelta(weeks=week)
            for day in (4, 5):
                self.upload(f"w{week}-{day}", monday + timedelta(days=day))
        result = self.results()
        self.assertEqual(result["ramp"]["consecutive_weeks_at_2plus"], 4)
        self.assertTrue(result["ramp"]["eligible"])

    def test_missing_database_and_unmigrated_schema_remain_unchanged(self):
        missing = self.path.parent / "missing.sqlite"
        self.assertEqual(own_channel.results(missing, self.config)["status"], "not_found")
        self.assertFalse(missing.exists())
        old = self.path.parent / "old.sqlite"
        with sqlite3.connect(old) as connection:
            connection.executescript(db.SCHEMA.replace(",\n    own INTEGER NOT NULL DEFAULT 0", ""))
        connection.close()
        before = old.read_bytes()
        self.assertEqual(own_channel.results(old, self.config)["status"], "not_found")
        self.assertEqual(old.read_bytes(), before)

    def test_old_database_own_migration_preserves_channel(self):
        old = self.path.parent / "old.sqlite"
        with sqlite3.connect(old) as connection:
            connection.executescript(db.SCHEMA.replace(",\n    own INTEGER NOT NULL DEFAULT 0", ""))
            connection.execute("INSERT INTO channel (id, market, first_seen, fetched_at) VALUES ('old', 'US', ?, ?)",
                               (db.timestamp(self.now), db.timestamp(self.now)))
        connection.close()
        for _ in range(2):
            connection = db.connect(old)
            try:
                self.assertEqual(tuple(connection.execute("SELECT id, own FROM channel").fetchone()), ("old", 0))
            finally:
                connection.close()
