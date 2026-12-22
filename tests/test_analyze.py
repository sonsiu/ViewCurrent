"""Offline M2 export and migration tests with hand-calculated fixture gains."""

from datetime import UTC, datetime, timedelta
import hashlib
import json
from pathlib import Path
import re
import sqlite3
from tempfile import TemporaryDirectory
import unittest

from collector import analyze, db


NOW = datetime(2026, 12, 4, 12, tzinfo=UTC)
CONFIG = {
    "markets": [{"id": "US", "relevanceLanguage": "en"}, {"id": "VN", "relevanceLanguage": "vi"}],
    "daily_unit_budget": 6000,
    "daily_search_calls": 100,
}
TOPIC = "https://en.wikipedia.org/wiki/Science"


class AnalyzeTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "fixture.sqlite"
        self.connection = db.connect(self.path)
        self.addCleanup(self.connection.close)

    def video(self, video_id, *, age, snapshots, channel=None, title="Black holes explained",
              match=1, short=False, market="US", topic=TOPIC, duration=None, tags=()):
        channel = channel or video_id
        self.connection.execute(
            """INSERT OR IGNORE INTO channel
               (id, title, subscriber_count, market, first_seen, fetched_at) VALUES (?, ?, 25000, ?, ?, ?)""",
            (channel, channel, market, db.timestamp(NOW), db.timestamp(NOW)),
        )
        self.connection.execute(
            """INSERT INTO video
               (id, channel_id, market, title, published_at, fetched_at, duration_s,
                is_short, lang_match, topic_categories_json, tags_json)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (video_id, channel, market, title, db.timestamp(NOW - timedelta(hours=age)), db.timestamp(NOW),
             duration if duration is not None else (45 if short else 500), int(short), match,
             json.dumps([topic]) if topic else None, json.dumps(tags)),
        )
        self.connection.executemany(
            "INSERT INTO snapshot (video_id, ts, views) VALUES (?, ?, ?)",
            [(video_id, db.timestamp(NOW - timedelta(hours=hours)), views) for hours, views in snapshots],
        )

    def export(self):
        self.connection.commit()
        return analyze.build_export(self.path, CONFIG, NOW)

    def test_niche_ids_are_stable_across_exports_and_support_vietnamese(self):
        seeds = (("US", TOPIC, "Science", "black holes"), ("VN", None, "", "ẩm thực"))
        for market, topic_url, topic, phrase in seeds:
            for index in range(3):
                self.video(f"{market}-shared-{index}", age=1, snapshots=[(0, 10)], market=market,
                           topic=topic_url, title=phrase)
        first = self.export()
        # An earlier-sorting seed changes the old enumeration index, and the shared
        # seed gains another member without changing its identity.
        for market, topic_url, topic, phrase in seeds:
            for index in range(3):
                self.video(f"{market}-other-{index}", age=1, snapshots=[(0, 20)], market=market,
                           topic=topic_url, title="aardvark animals")
            self.video(f"{market}-extra", age=1, snapshots=[(0, 15)], market=market,
                       topic=topic_url, title=phrase)
        second = self.export()
        for market, topic_url, topic, phrase in seeds:
            expected = f"{market}-long-" + hashlib.sha1((topic + "\x1f" + phrase).encode("utf-8")).hexdigest()[:8]
            before = next(entry for entry in first["markets"] if entry["id"] == market)
            after = next(entry for entry in second["markets"] if entry["id"] == market)
            self.assertEqual(before["kinds"]["long"]["niches"][0]["id"], expected)
            self.assertIn(expected, [item["id"] for item in after["kinds"]["long"]["niches"]])
            self.assertTrue(all(item["niche_id"] == expected for item in after["videos"]
                                if "shared" in item["id"] or "extra" in item["id"]))
            self.assertRegex(expected, r"^(US|VN)-long-[0-9a-f]{8}$")

    def test_tolerance_exact_gain_null_and_scope(self):
        # Late edge (+6h relative to the target) yields 100-45=55 over 18h.
        # Early edges yield 100-20=80 over 180h and 100-10=90 over 744h.
        self.video("edges", age=750, snapshots=[(744, 10), (180, 20), (18, 45), (0, 100)])
        # Exactly-newer video has all 37 views over 4h, even with alternate snapshots.
        self.video("new", age=4, snapshots=[(2, 12), (0, 37)], match=None)
        # The 17.99h snapshot misses 24h, and 180.01h misses 7d. 30d is exact.
        self.video("outside", age=200, snapshots=[(180.01, 50), (17.99, 80), (0, 100)])
        # At precisely 24h old the exact-new rule applies only to the longer windows.
        self.video("boundary", age=24, snapshots=[(0, 5)])
        # Both candidates are 1h away. The older one wins the tie, giving 100-10=90.
        self.video("tie", age=32, snapshots=[(25, 10), (23, 20), (0, 100)])
        self.video("short", age=1, snapshots=[(0, 80)], short=True)
        self.video("excluded", age=1, snapshots=[(0, 10000)], match=0)
        self.video("missing", age=750, snapshots=[(0, 42)])
        export = self.export()
        market = export["markets"][0]
        videos = {video["id"]: video for video in market["videos"]}
        self.assertEqual(videos["edges"]["gain"], {"24h": 55, "7d": 80, "30d": 90})
        self.assertEqual(videos["edges"]["span_hours"], {"24h": 18, "7d": 180, "30d": 744})
        self.assertEqual(videos["new"]["gain"], dict.fromkeys(analyze.WINDOWS, 37))
        self.assertTrue(videos["new"]["lang_unverified"])
        self.assertFalse(videos["edges"]["lang_unverified"])
        # With neither ranking gain, this video counts in aggregates but is not exported.
        self.assertNotIn("outside", videos)
        measured, _ = analyze.load_videos(self.connection, {"US": "en"}, None)
        outside = next(video.item for _, video in measured if video.item["id"] == "outside")
        self.assertEqual(outside["gain"], {"24h": None, "7d": None, "30d": 100})
        self.assertIsNone(videos["boundary"]["gain"]["24h"])
        self.assertEqual(videos["tie"]["gain"]["24h"], 90)
        self.assertNotIn("excluded", videos)
        self.assertNotIn("missing", videos)
        self.assertEqual(market["coverage"]["videos"], 7)
        self.assertEqual(market["windows"]["24h"]["span_hours"], {"min": 1, "median": 11, "max": 25})
        self.assertEqual(market["windows"]["24h"]["videos_insufficient"], 3)
        self.assertEqual(market["windows"]["30d"]["crosses_change"], "2026-11-16")
        self.assertEqual(market["kinds"]["short"]["formats"][0]["gain"]["7d"], 80)
        niche = market["kinds"]["long"]["niches"][0]
        self.assertEqual(niche["gain"], {"24h": 182, "7d": 222, "30d": 332})
        self.assertEqual(niche["videos"], 6)
        self.assertEqual(niche["topics"], ["Science"])

    def test_market_country_filter_and_export_metadata(self):
        for market in ("US", "VN"):
            for name, title in (("listed", "Latin title"), ("indic", "News हिंदी"),
                                ("latin", "Latin title"), ("known", "News हिंदी")):
                self.video(f"{market}-{name}", age=1, snapshots=[(0, 50)], market=market, title=title)
        self.connection.execute("UPDATE channel SET country = 'IN' WHERE id LIKE '%-listed'")
        self.connection.execute("UPDATE channel SET country = 'CA' WHERE id LIKE '%-known'")
        self.connection.commit()
        config = {**CONFIG, "markets": [{**CONFIG["markets"][0], "exclude_channel_countries": ["IN"]},
                                        CONFIG["markets"][1]]}
        export = analyze.build_export(self.path, config, NOW)
        self.assertEqual(export["schema_version"], 3)
        self.assertEqual(export["filters"], {
            "lang_match": [1, None], "exclude_channel_countries": {"US": ["IN"], "VN": []},
            "exclude_indic_titles_when_country_unknown": True,
        })
        us, vn = export["markets"]
        self.assertEqual({video["id"] for video in us["videos"]}, {"US-latin", "US-known"})
        self.assertEqual(vn["coverage"]["videos"], 4)

    def test_breakouts_minimum_bucket_and_shapes(self):
        # 31 measured videos with gains 100 down to 70 give ceil(31/10)=4 breakouts
        # across 4 channels and total 2,635. The largest share is 100/2635.
        for index in range(31):
            self.video(f"b{index:02}", age=72, snapshots=[(0, 100 - index)],
                       channel="returning" if index == 0 else None, title="Orbit mechanics explained")
        # This channel's older video is in the same niche, but has no measured 7d gain.
        self.video("older", age=300, snapshots=[(0, 90)], channel="returning", title="Orbit mechanics explained")
        # Nine measured plus one insufficient in a bucket do not qualify.
        for index in range(9):
            self.video(f"m{index:02}", age=240, snapshots=[(168, 10), (0, 20)], title="Rocket science explained")
        self.video("m_missing", age=240, snapshots=[(0, 30)], title="Rocket science explained")
        # One exactly 70% video, 70 / (70 + 30 + 0), is a Spike.
        for video_id, gain in (("s0", 70), ("s1", 30), ("s2", 0)):
            self.video(video_id, age=72, snapshots=[(0, gain)], title="Stellar physics explained")
        # A measured 0 is preserved, with no shape or share.
        for video_id in ("z0", "z1", "z2"):
            self.video(video_id, age=72, snapshots=[(0, 0)], title="Lunar geology explained")

        market = self.export()["markets"][0]
        niches = {entry["shape"]: entry for entry in market["kinds"]["long"]["niches"]}
        broad = niches["Broad"]
        self.assertEqual(broad["breakout_channels"], 4)
        self.assertEqual(broad["breakouts"], 4)
        self.assertEqual(broad["new_entrant_breakouts"], 3)
        self.assertAlmostEqual(broad["top_video_share"], 100 / 2635)
        self.assertEqual(broad["top_video_ids"], [f"b{i:02}" for i in range(10)])
        self.assertEqual(niches["Mixed"]["breakouts"], 0)
        self.assertEqual(niches["Spike"]["top_video_share"], 0.7)
        self.assertEqual(niches[None]["gain"]["7d"], 0)
        self.assertIsNone(niches[None]["top_video_share"])

    def test_wow_durability_daily_and_coverage(self):
        # Same-video growth = (60-40)/40 = 50%. Durability = 200-75=125.
        # For D=Dec 4, the last snapshots on D and D-1 give 200-170=30.
        self.video("complete", age=720, snapshots=[
            (528, 75), (336, 100), (168, 140), (25, 160), (22, 170), (2, 190), (0, 200)
        ])
        # Growth excludes this video, which has a 7d gain but no earlier comparison week.
        # Its last snapshot is after the run finish, but the prior snapshot is within coverage.
        self.video("partial", age=240, snapshots=[(168, 20), (4, 100), (-1, 120)])
        self.video("stale", age=600, snapshots=[(36, 100)])
        columns = "(started_at, finished_at, quota_day, units, search_calls, errors, purge_json)"
        rows = [
            (NOW - timedelta(hours=10), NOW - timedelta(hours=9), 11, 5, None, None),
            (NOW - timedelta(hours=3), NOW, 22, 1, "budget limit", json.dumps(
                dict(snapshots=2, videos=1, channels=0, out=0, evidence=0))),
            (NOW, None, 1, 0, None, None),
        ]
        self.connection.executemany(
            f"INSERT INTO collection_run {columns} VALUES (?, ?, '2026-12-04', ?, ?, ?, ?)",
            [(db.timestamp(start), db.timestamp(finish) if finish else None, units, searches, errors, purge)
             for start, finish, units, searches, errors, purge in rows],
        )
        export = self.export()
        market = export["markets"][0]
        niche = market["kinds"]["long"]["niches"][0]
        self.assertEqual(niche["growth_wow"], 0.5)
        self.assertEqual(niche["durability"], 125)
        self.assertEqual(niche["daily"], [{"date": "2026-12-04", "gain": 30, "videos": 1}])
        self.assertEqual(market["coverage"]["good_snapshot_pct"], 2 / 3)
        self.assertTrue(market["coverage"]["low"])
        health = export["health"]
        self.assertEqual(health["last_successful_run_at"], db.timestamp(NOW - timedelta(hours=9)))
        self.assertEqual([row["id"] for row in health["runs"]], [3, 2, 1])
        self.assertEqual(health["gaps"][0]["hours"], 7)
        self.assertEqual(health["runs"][1]["purge"]["snapshots"], 2)
        self.assertEqual(health["quota_days"], [
            {"quota_day": "2026-12-04", "units": 34, "unit_budget": 6000, "search_calls": 6, "search_budget": 100}
        ])

    def test_vietnamese_phrases_and_format_patterns(self):
        for index in range(3):
            self.video(f"vn{index}", age=4, snapshots=[(0, 80)], market="VN",
                       title="Giải thích thiên văn học trẻ", tags=["tinh vân"])
        market = self.export()["markets"][1]
        kind = market["kinds"]["long"]
        self.assertEqual(kind["niches"][0]["phrases"][0].count(" "), 3)
        self.assertIn("tinh vân", [keyword["phrase"] for keyword in kind["keywords"]])
        self.assertIn("explained", [format_["id"] for format_ in kind["formats"]])

    def test_niches_require_three_distinct_channels(self):
        for index in range(10):
            self.video(f"orbit{index}", age=72, snapshots=[(0, 100 - index)],
                       channel=f"channel{index % 2}", title="Orbit mechanics")
        market = self.export()["markets"][0]
        self.assertEqual(market["kinds"]["long"]["niches"], [])
        self.assertEqual(len(market["videos"]), 10)
        for video in market["videos"]:
            self.assertIsNone(video["niche_id"])
            self.assertFalse(video["breakout"])

        self.video("orbit10", age=72, snapshots=[(0, 90)], channel="channel2", title="Orbit mechanics")
        market = self.export()["markets"][0]
        niche, = market["kinds"]["long"]["niches"]
        self.assertEqual(niche["channels"], 3)
        self.assertEqual({video["niche_id"] for video in market["videos"]}, {niche["id"]})

    def test_ranked_caps_and_export_references(self):
        for index in range(102):
            for member in range(3):
                self.video(f"v{index}-{member}", age=4, snapshots=[(0, index + 1)], short=True,
                           title=f"seed{index} cluster", topic=f"{TOPIC}_{index}" if index else None)

        market = self.export()["markets"][0]
        groups = market["kinds"]["short"]
        ranked_phrases = [f"seed{index} cluster" for index in range(101, 1, -1)]
        self.assertEqual([entry["phrase"] for entry in groups["keywords"]], ranked_phrases)
        self.assertEqual([entry["phrases"][0] for entry in groups["niches"]], ranked_phrases)
        self.assertEqual(len(groups["topics"]), 101)

        videos = {video["id"]: video for video in market["videos"]}
        referenced = {video_id for entries in groups.values() for entry in entries
                      for video_id in entry["top_video_ids"]}
        self.assertEqual(set(videos), referenced)
        self.assertEqual(set(videos), {f"v{index}-{member}" for index in range(1, 102) for member in range(3)})
        self.assertEqual({channel["id"] for channel in market["channels"]},
                         {video["channel_id"] for video in videos.values()})
        self.assertIsNone(videos["v1-0"]["niche_id"])
        niche_ids = {entry["id"] for entry in groups["niches"]}
        self.assertEqual({video["niche_id"] for video in videos.values()}, niche_ids | {None})

    def test_markdown_limit_and_contract_references(self):
        for market in ("US", "VN"):
            for short in (False, True):
                for index in range(17):
                    for repeat in range(3):
                        self.video(f"{market}-{short}-{index}-{repeat}", age=25, snapshots=[(0, 7)],
                                   market=market, short=short, title=(
                                       f"topic{index}tag pine{index}wood rock{index}stone vs "
                                       f"how to top 10 rivers explained {'x' * 64}"
                                   ), topic=TOPIC + f"_{index}")
        export = self.export()
        contract = (db.REPO_ROOT / "docs" / "export-schema.md").read_text(encoding="utf-8")
        top = contract.split("## Top level", 1)[1].split("## ", 1)[0]
        self.assertEqual(set(export), set(re.findall(r'^  "(\w+)":', top, re.MULTILINE)))
        for market in export["markets"]:
            ids = {video["id"] for video in market["videos"]}
            channels = {channel["id"] for channel in market["channels"]}
            self.assertEqual(channels, {video["channel_id"] for video in market["videos"]})
            referenced = set()
            for kind, groups in market["kinds"].items():
                kind_ids = {video["id"] for video in market["videos"] if video["inferred_short"] == (kind == "short")}
                niche_ids = {entry["id"] for entry in groups["niches"]}
                for video in market["videos"]:
                    if video["id"] in kind_ids and video["niche_id"] is not None:
                        self.assertIn(video["niche_id"], niche_ids)
                for entries in groups.values():
                    for item in entries:
                        self.assertLessEqual(len(item["top_video_ids"]), 10)
                        self.assertLessEqual(set(item["top_video_ids"]), kind_ids)
                        referenced.update(item["top_video_ids"])
            self.assertEqual(ids, referenced)
        report = analyze.markdown(export)
        self.assertLessEqual(len(report), 15_000)
        self.assertIn("insufficient data", report)
        self.assertIn("Lists truncated", report)
        self.assertIn("Keywords (Candidate)", report)


class MigrationTests(unittest.TestCase):
    def test_old_channels_acquire_nullable_country(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "old.sqlite"
            with sqlite3.connect(path) as connection:
                connection.executescript(db.SCHEMA.replace(",\n    country TEXT", ""))
                connection.execute(
                    "INSERT INTO channel (id, market, first_seen, fetched_at) VALUES ('a', 'US', ?, ?)",
                    (db.timestamp(NOW), db.timestamp(NOW)),
                )
            connection.close()
            config = {**CONFIG, "markets": [{**CONFIG["markets"][0], "exclude_channel_countries": ["IN"]}]}
            self.assertEqual(analyze.build_export(path, config, NOW)["schema_version"], 3)
            connection = db.connect(path)
            try:
                self.assertEqual(tuple(connection.execute("SELECT id, country FROM channel").fetchone()),
                                 ("a", None))
            finally:
                connection.close()

    def test_old_run_survives_purge_json_migration(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "old.sqlite"
            with sqlite3.connect(path) as connection:
                connection.executescript(db.SCHEMA.replace(",\n    purge_json TEXT", ""))
                connection.execute(
                    "INSERT INTO collection_run (started_at, quota_day, units) VALUES (?, ?, 28)",
                    (db.timestamp(NOW), "2026-12-04"),
                )
            connection.close()
            # Read-only analysis is also supported before the first post-upgrade collection.
            self.assertIsNone(analyze.build_export(path, CONFIG, NOW)["health"]["runs"][0]["purge"])
            for _ in range(2):
                connection = db.connect(path)
                try:
                    self.assertEqual(tuple(connection.execute(
                        "SELECT id, units, purge_json FROM collection_run"
                    ).fetchone()), (1, 28, None))
                finally:
                    connection.close()


if __name__ == "__main__":
    unittest.main()
