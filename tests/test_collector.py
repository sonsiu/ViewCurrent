from contextlib import closing, redirect_stderr, redirect_stdout
from datetime import UTC, datetime, timedelta
from http.client import IncompleteRead
from io import BytesIO, StringIO
import json
import os
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import ANY, call, patch
from urllib.error import HTTPError, URLError
from urllib.parse import quote_plus

from collector import analyze, collect, db, purge, report, yt


NOW = datetime(2026, 12, 1, 20, tzinfo=UTC)


def search_hit(video_id, channel_id, published=NOW):
    return {
        "id": {"videoId": video_id},
        "snippet": {"channelId": channel_id, "publishedAt": db.timestamp(published)},
    }


def video_item(video_id, channel_id, live="none"):
    return {
        "id": video_id,
        "snippet": {
            "channelId": channel_id, "publishedAt": db.timestamp(NOW),
            "liveBroadcastContent": live, "title": "A video", "tags": ["test"], "categoryId": "2",
        },
        "contentDetails": {"duration": "PT3M"},
        "player": {"embedWidth": 720, "embedHeight": 720},
        "statistics": {"viewCount": "24", "commentCount": "3"},
        "topicDetails": {"topicCategories": ["https://example.com/Category"]},
    }


def channel_item(channel_id):
    return {
        "id": channel_id,
        "snippet": {"title": "Public channel"},
        "statistics": {"hiddenSubscriberCount": True},
        "contentDetails": {"relatedPlaylists": {"uploads": f"uploads-{channel_id}"}},
    }


class PacificTimeTests(unittest.TestCase):
    def test_spring_transition_and_midnights(self):
        before = datetime(2026, 3, 8, 9, 59, tzinfo=UTC)
        after = before + timedelta(minutes=1)
        self.assertEqual(collect.pacific_time(before).isoformat(), "2026-03-08T01:59:00-08:00")
        self.assertEqual(collect.pacific_time(after).isoformat(), "2026-03-08T03:00:00-07:00")
        self.assertEqual(collect.quota_day(datetime(2026, 3, 8, 7, 59, tzinfo=UTC)), "2026-03-07")
        self.assertEqual(collect.quota_day(datetime(2026, 3, 8, 8, tzinfo=UTC)), "2026-03-08")
        self.assertEqual(collect.quota_day(datetime(2026, 3, 9, 6, 59, tzinfo=UTC)), "2026-03-08")
        self.assertEqual(collect.quota_day(datetime(2026, 3, 9, 7, tzinfo=UTC)), "2026-03-09")

    def test_fall_transition_and_midnights(self):
        before = datetime(2026, 11, 1, 8, 59, tzinfo=UTC)
        after = before + timedelta(minutes=1)
        self.assertEqual(collect.pacific_time(before).isoformat(), "2026-11-01T01:59:00-07:00")
        self.assertEqual(collect.pacific_time(after).isoformat(), "2026-11-01T01:00:00-08:00")
        self.assertEqual(collect.quota_day(datetime(2026, 11, 1, 6, 59, tzinfo=UTC)), "2026-10-31")
        self.assertEqual(collect.quota_day(datetime(2026, 11, 1, 7, tzinfo=UTC)), "2026-11-01")
        self.assertEqual(collect.quota_day(datetime(2026, 11, 2, 7, 59, tzinfo=UTC)), "2026-11-01")
        self.assertEqual(collect.quota_day(datetime(2026, 11, 2, 8, tzinfo=UTC)), "2026-11-02")


class YouTubeTests(unittest.TestCase):
    def setUp(self):
        sleeper = patch.object(yt, "sleep")
        self.sleep = sleeper.start()
        self.addCleanup(sleeper.stop)

    def test_duration_and_shorts(self):
        self.assertEqual(yt.duration_seconds("P1DT2H3M4S"), 93784)
        self.assertEqual(yt.duration_seconds("PT180.5S"), 180.5)
        self.assertEqual(yt.duration_seconds("P0D"), 0)
        for value in ("P", "PT", "P1DT", "2:59"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                yt.duration_seconds(value)
        self.assertTrue(yt.is_short(180, 720, 720))
        self.assertTrue(yt.is_short(20, 480, 720))
        self.assertFalse(yt.is_short(181, 720, 720))
        self.assertFalse(yt.is_short(20, 720, 480))
        self.assertFalse(yt.is_short(20, None, 720))

    def test_quota_errors_and_key_redaction(self):
        secret = "secret+& test"
        for status, reason, message, error_class in (
            (403, "quotaExceeded", "Failed", yt.QuotaExceeded),
            (403, "dailyLimitExceeded", "Failed", yt.QuotaExceeded),
            (403, "rateLimitExceeded", "Failed", yt.QuotaExceeded),
            (429, "forbidden", "Failed", yt.QuotaExceeded),
            (403, "forbidden", "Quota exceeded for quota metric Search Queries", yt.QuotaExceeded),
            (403, "forbidden", "Failed", yt.APIError),
            (503, "quotaExceeded", "Failed", yt.QuotaExceeded),
        ):
            with self.subTest(status=status, reason=reason, message=message), patch.object(
                yt, "read_api_key", return_value=secret
            ):
                response = {"error": {
                    "errors": [{"reason": "unrelated"}, {"reason": reason}],
                    "message": f"{message} for {secret} at https://example.com/?key={quote_plus(secret)}",
                }}
                error = HTTPError("https://example.com/", status, "Error", None,
                                  BytesIO(json.dumps(response).encode()))
                with patch.object(yt, "urlopen", side_effect=error) as request:
                    with self.assertRaises(yt.APIError) as caught:
                        yt.api_get("videos", {"id": "v"})
                self.assertIs(type(caught.exception), error_class)
                self.assertEqual(caught.exception.status, status)
                request.assert_called_once()
                self.assertEqual(request.call_args.kwargs["timeout"], 30)
                self.assertIn("HTTPError", str(caught.exception))
                self.assertNotIn(secret, str(caught.exception))
                self.assertNotIn(quote_plus(secret), str(caught.exception))
                self.assertNotIn("https://example.com/", str(caught.exception))
        self.sleep.assert_not_called()

    def test_three_timeouts_report_exception_class_without_request_details(self):
        url = "https://example.com/?key=secret"
        with patch.object(yt, "read_api_key", return_value="secret"), patch.object(
            yt, "urlopen", side_effect=TimeoutError(url)
        ) as request:
            with self.assertRaises(yt.APIError) as caught:
                yt.api_get("videos", {})
        self.assertIsNone(caught.exception.status)
        self.assertEqual(str(caught.exception), "videos request failed after 3 attempts: TimeoutError")
        self.assertEqual(request.call_count, 3)
        self.assertEqual(self.sleep.call_args_list, [call(2), call(8)])

    def test_transient_failures_retry(self):
        for failure in (
            URLError(TimeoutError()), ConnectionError(), OSError(), IncompleteRead(b"{"), BytesIO(b"{"),
            *(HTTPError("https://example.com/", status, "Error", None, BytesIO(b""))
              for status in (500, 502, 503, 504)),
        ):
            with self.subTest(failure=failure), patch.object(yt, "read_api_key", return_value="test"):
                self.sleep.reset_mock()
                with patch.object(yt, "urlopen", side_effect=[failure, BytesIO(b'{"items": []}')]) as request:
                    self.assertEqual(yt.api_get("videos", {}), {"items": []})
                self.assertEqual(request.call_count, 2)
                self.sleep.assert_called_once_with(2)

    def test_not_found_is_not_retried(self):
        error = HTTPError("https://example.com/?key=secret", 404, "Error", None, BytesIO(b"{"))
        with patch.object(yt, "read_api_key", return_value="secret"), patch.object(
            yt, "urlopen", side_effect=error
        ) as request:
            with self.assertRaises(yt.APIError) as caught:
                yt.api_get("videos", {})
        self.assertEqual(caught.exception.status, 404)
        self.assertEqual(str(caught.exception), "videos request failed: HTTPError (HTTP 404)")
        request.assert_called_once()
        self.sleep.assert_not_called()


class CollectorTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.connection = db.connect(self.root / "db.sqlite")
        self.addCleanup(self.connection.close)
        self.config = json.loads((db.REPO_ROOT / "config.json").read_text(encoding="utf-8"))
        api = patch.object(collect, "api_get", side_effect=AssertionError("Unexpected API call"))
        self.api = api.start()
        self.addCleanup(api.stop)

    def run_collector(self, now=NOW, *, no_search=False):
        run = collect.Collection(self.connection, self.config, lambda: now)
        code = run.run(no_search=no_search, root=self.root)
        self.assertIsNotNone(self.connection.execute(
            "SELECT finished_at FROM collection_run WHERE id = ?", (run.run_id,)
        ).fetchone()[0])
        return code, run

    def test_stale_unfinished_previous_run_reports_failure_after_collection(self):
        started = db.timestamp(NOW - timedelta(hours=1, seconds=1))
        with self.connection:
            self.connection.execute(
                "INSERT INTO collection_run (started_at, quota_day) VALUES (?, ?)",
                (started, collect.quota_day(NOW)),
            )
        self.insert_video("due")
        self.api.side_effect = [
            yt.APIError("Snapshot request failed"), {"items": [channel_item("A")]},
        ]

        code, run = self.run_collector(no_search=True)

        self.assertEqual(code, 3)
        self.assertEqual(self.api.call_args_list, [
            call("videos", ANY, before_retry=ANY), call("channels", ANY, before_retry=ANY),
        ])
        note = f"Previous run started {started} did not finish (killed or crashed)"
        saved_errors = self.connection.execute(
            "SELECT errors FROM collection_run WHERE id = ?", (run.run_id,)
        ).fetchone()[0]
        self.assertIn(note, saved_errors.splitlines())
        with redirect_stdout(StringIO()), redirect_stderr(StringIO()) as stderr:
            run.print_summary()
        self.assertEqual(stderr.getvalue().splitlines()[-1], note)

    def test_recent_or_finished_previous_run_is_ignored(self):
        for age, finished in ((timedelta(minutes=59), None), (timedelta(hours=2), NOW)):
            with self.subTest(age=age, finished=finished):
                day = collect.quota_day(NOW)
                with self.connection:
                    self.connection.execute("DELETE FROM collection_run")
                    self.connection.executemany(
                        "INSERT INTO collection_run (started_at, finished_at, quota_day) VALUES (?, ?, ?)",
                        (
                            (db.timestamp(NOW - timedelta(hours=3)), None, day),
                            (db.timestamp(NOW - age), db.timestamp(finished) if finished else None, day),
                        ),
                    )
                code, run = self.run_collector(no_search=True)
                self.assertEqual(code, 0)
                self.assertEqual(run.errors, [])

    def test_retry_success_charges_both_attempts(self):
        run = collect.Collection(self.connection, self.config, lambda: NOW)
        with patch.object(collect, "api_get", yt.api_get), patch.object(
            yt, "read_api_key", return_value="test"
        ), patch.object(yt, "sleep") as sleep, patch.object(
            yt, "urlopen", side_effect=[TimeoutError(), BytesIO(b'{"items": []}')]
        ) as request:
            with run.batch():
                self.assertEqual(run.request("videos", {}), {"items": []})
        self.assertEqual(request.call_count, 2)
        self.assertEqual(db.daily_usage(self.connection, run.day)["units"], 2)
        sleep.assert_called_once_with(2)

    def test_retry_stops_at_unit_budget_and_preserves_attempted_units(self):
        self.config["daily_unit_budget"] = 2
        run = collect.Collection(self.connection, self.config, lambda: NOW)
        with patch.object(collect, "api_get", yt.api_get), patch.object(
            yt, "read_api_key", return_value="test"
        ), patch.object(yt, "sleep"), patch.object(yt, "urlopen", side_effect=TimeoutError) as request:
            with self.assertRaises(collect.BudgetStop), run.batch():
                run.request("videos", {})
        self.assertEqual(request.call_count, 2)
        self.assertEqual(db.daily_usage(self.connection, run.day)["units"], 2)

    def test_search_retries_charge_market_calls_and_stop_at_market_limit(self):
        self.config.update(markets=self.config["markets"][:2], daily_search_calls=4)
        run = collect.Collection(self.connection, self.config, lambda: NOW)
        market = self.config["markets"][0]["id"]
        run.limits[market] = 2
        with self.connection:
            self.connection.execute(
                "INSERT INTO market_day (quota_day, market, categories_json) VALUES (?, ?, '[]')",
                (run.day, market),
            )
        with patch.object(collect, "api_get", yt.api_get), patch.object(
            yt, "read_api_key", return_value="test"
        ), patch.object(yt, "sleep"), patch.object(yt, "urlopen", side_effect=TimeoutError) as request:
            with run.batch():
                run.request("search", {}, market)
        self.assertEqual(request.call_count, 2)
        self.assertEqual(dict(db.daily_usage(self.connection, run.day)), {"search_calls": 2, "units": 0})
        self.assertEqual(run.markets[market]["search_calls"], 2)
        self.assertEqual(self.connection.execute(
            "SELECT search_calls FROM market_day WHERE quota_day = ? AND market = ?", (run.day, market)
        ).fetchone()["search_calls"], 2)
        self.assertEqual(run.errors, ["search request failed after 2 attempts: TimeoutError"])

    def insert_channel(self, channel_id, *, count=0, tracked=0, playlist=None, fetched=NOW, country=None):
        with self.connection:
            self.connection.execute(
                """INSERT INTO channel (id, seen_count, tracked, uploads_playlist_id,
                                       market, first_seen, fetched_at, country)
                   VALUES (?, ?, ?, ?, 'US', ?, ?, ?)""",
                (channel_id, count, tracked, playlist, db.timestamp(fetched), db.timestamp(fetched), country),
            )

    def insert_video(self, video_id, *, channel_id="A", published=NOW, fetched=NOW):
        with self.connection:
            self.connection.execute(
                """INSERT INTO video (id, channel_id, market, published_at, fetched_at)
                   VALUES (?, ?, 'US', ?, ?)""",
                (video_id, channel_id, db.timestamp(published), db.timestamp(fetched)),
            )

    def insert_snapshot(self, video_id, ts=NOW):
        with self.connection:
            self.connection.execute("INSERT INTO snapshot VALUES (?, ?, 10, 1, 2)",
                                    (video_id, db.timestamp(ts)))

    def test_own_channel_bypasses_cap_country_indic_and_language_and_is_not_exported(self):
        self.config.update(own_channel={"channel": "UCown", "market": "US"}, max_tracked_channels=1)
        self.insert_channel("competitor", count=10)
        self.insert_channel("UCown", country="IN")
        self.insert_video("own-video", channel_id="UCown")
        self.connection.execute("UPDATE video SET lang_match = 0, title = 'नमस्ते' WHERE id = 'own-video'")
        self.connection.commit()
        uploaded = []

        def respond(resource, params, *, before_retry):
            if resource == "channels":
                return {"items": [{**channel_item(channel_id),
                                    "snippet": {"title": "Own unique title" if channel_id == "UCown" else "Other",
                                                "country": "IN" if channel_id == "UCown" else "US"}}
                                   for channel_id in params["id"].split(",")]}
            if resource == "playlistItems":
                uploaded.append(params["playlistId"])
                return {"items": [{"contentDetails": {"videoId": "own-video", "videoPublishedAt": db.timestamp(NOW)}}]}
            self.assertEqual(resource, "videos")
            item = video_item("own-video", "UCown")
            item["snippet"].update(title="Own unique upload", defaultAudioLanguage="hi")
            return {"items": [item]}

        self.api.side_effect = respond
        run = collect.Collection(self.connection, self.config, lambda: NOW)
        run.track_own_channel()
        run.promote_channels()
        self.assertEqual([tuple(row) for row in self.connection.execute(
            "SELECT id, own, tracked FROM channel ORDER BY id")], [("UCown", 1, 1), ("competitor", 0, 1)])
        run.refresh_channels()
        run.uploads()
        run.snapshot()
        self.assertCountEqual(uploaded, ["uploads-UCown", "uploads-competitor"])
        self.assertEqual(self.connection.execute("SELECT COUNT(*) FROM snapshot").fetchone()[0], 1)
        self.assertEqual(self.connection.execute("SELECT lang_match FROM video").fetchone()[0], 0)
        # Also test the unknown-country Indic branch, independently of the language filter.
        self.connection.execute("UPDATE channel SET country = NULL WHERE own = 1")
        self.connection.execute("UPDATE video SET title = 'नमस्ते', lang_match = 1")
        self.connection.execute("DELETE FROM channel_day WHERE channel_id = 'UCown'")
        self.connection.commit()
        run.uploads()
        self.assertEqual(uploaded.count("uploads-UCown"), 2)
        later = collect.Collection(self.connection, self.config, lambda: NOW + timedelta(hours=3))
        later.snapshot()
        self.assertEqual(self.connection.execute("SELECT COUNT(*) FROM snapshot").fetchone()[0], 2)
        # Make the own video eligible for ordinary analysis so exclusion cannot
        # accidentally be provided by the market/language filters instead.
        self.connection.execute("UPDATE channel SET country = 'US' WHERE own = 1")
        self.connection.execute("UPDATE video SET title = 'Own unique upload', lang_match = 1")
        self.connection.commit()
        export = analyze.build_export(self.root / "db.sqlite", self.config, NOW)
        for market in export["markets"]:
            self.assertEqual(market["videos"], [])
            self.assertEqual(market["channels"], [])
            self.assertEqual(market["coverage"]["videos"], 0)
        for rendered in (json.dumps(export), analyze.markdown(export),
                         report.build(json.dumps(export), report.TEMPLATE.read_text(encoding="utf-8"))):
            self.assertNotIn("Own unique", rendered)
            self.assertNotIn("UCown", rendered)

    def test_own_handle_resolution_charges_one_unit_and_refreshes_before_uploads(self):
        self.config["own_channel"] = {"channel": "@mine", "market": "US"}
        self.api.side_effect = [
            {"items": [{"id": "UCmine"}]}, {"items": [channel_item("UCmine")]},
            {"items": [{"contentDetails": {"videoId": "own", "videoPublishedAt": db.timestamp(NOW)}}]},
            {"items": [video_item("own", "UCmine")]},
        ]
        code, run = self.run_collector(no_search=True)
        self.assertEqual(code, 0)
        self.assertEqual(self.api.call_args_list[0],
                         call("channels", {"part": "id", "forHandle": "@mine"}, before_retry=ANY))
        self.assertEqual(db.daily_usage(self.connection, run.day)["units"], 4)
        self.assertEqual([args.args[0] for args in self.api.call_args_list],
                         ["channels", "channels", "playlistItems", "videos"])
        self.assertEqual(tuple(self.connection.execute("SELECT id, own, tracked FROM channel").fetchone()),
                         ("UCmine", 1, 1))
        self.assertEqual(self.connection.execute("SELECT COUNT(*) FROM snapshot").fetchone()[0], 1)

    def test_own_handle_not_found_records_error_and_continues(self):
        self.config["own_channel"] = {"channel": "@missing", "market": "US"}
        self.insert_video("other")
        self.api.side_effect = [{"items": []}, {"items": [channel_item("A")]},
                                {"items": [video_item("other", "A")]}]
        code, run = self.run_collector(no_search=True)
        self.assertEqual(code, 0)
        self.assertEqual(db.daily_usage(self.connection, run.day)["units"], 3)
        errors = self.connection.execute("SELECT errors FROM collection_run WHERE id = ?", (run.run_id,)).fetchone()[0]
        self.assertIn("Own channel not found: @missing", errors)
        self.assertEqual(self.connection.execute("SELECT COUNT(*) FROM snapshot").fetchone()[0], 1)

    def test_search_budget_rotation_resume_and_reset(self):
        del self.config["search_durations"]
        categories = [
            {"id": category_id, "snippet": {"assignable": assignable}}
            for category_id, assignable in (("3", True), ("1", True), ("9", False), ("2", True))
        ]
        searches, category_calls = [], []

        def respond(resource, params, *, before_retry):
            if resource == "videoCategories":
                category_calls.append(params["regionCode"])
                return {"items": categories}
            self.assertEqual(resource, "search")
            self.assertEqual(params["part"], "id,snippet")
            self.assertEqual(params["order"], "viewCount")
            self.assertEqual(params["maxResults"], 50)
            self.assertEqual(params["type"], "video")
            self.assertEqual(params["relevanceLanguage"], {"US": "en", "VN": "vi"}[params["regionCode"]])
            searches.append((params["regionCode"], params["videoCategoryId"], params["videoDuration"]))
            return {"items": [], "nextPageToken": str(len(searches))}

        self.api.side_effect = respond
        code, first = self.run_collector()
        self.assertEqual(code, 0)
        self.assertEqual(first.markets["US"]["search_calls"], 70)
        self.assertEqual(first.markets["VN"]["search_calls"], 30)
        rotation = [
            ("1", "medium"), ("2", "long"), ("3", "any"),
            ("1", "long"), ("2", "any"), ("3", "medium"),
            ("1", "any"), ("2", "medium"), ("3", "long"),
        ]
        self.assertEqual(searches, [
            (market, *rotation[i % len(rotation)])
            for market, calls in (("US", 70), ("VN", 30)) for i in range(calls)
        ])
        stdout, stderr = StringIO(), StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            first.print_summary()
        self.assertIn("General units", stdout.getvalue())
        code, second = self.run_collector(NOW + timedelta(hours=7))
        self.assertEqual(code, 0)
        self.assertEqual(second.markets["US"]["search_calls"], 0)
        self.assertEqual(second.markets["VN"]["search_calls"], 0)
        self.assertEqual(category_calls, ["US", "VN"])
        self.assertEqual(dict(db.daily_usage(self.connection, first.day)), {"search_calls": 100, "units": 2})
        second_record = self.connection.execute(
            "SELECT gaps_note FROM collection_run WHERE id = ?", (second.run_id,)
        ).fetchone()
        self.assertIn("7.0 hours", second_record["gaps_note"])
        self.run_collector(NOW + timedelta(hours=8))
        self.assertEqual(len(searches), 100)
        _, next_day = self.run_collector(NOW + timedelta(hours=12))
        self.assertEqual(next_day.day, "2026-12-02")
        self.assertEqual(next_day.markets["US"]["search_calls"], 70)
        self.assertEqual(next_day.markets["VN"]["search_calls"], 30)
        self.assertEqual(category_calls, ["US", "VN", "US", "VN"])
        self.assertEqual(searches[100], ("US", "1", "medium"))

    def test_search_quota_stops_discovery_and_persists_across_markets(self):
        self.insert_channel("A", tracked=1, playlist="uploads-A")
        self.insert_video("v")
        self.api.side_effect = [
            {"items": [{"id": "1", "snippet": {"assignable": True}}]},
            yt.QuotaExceeded("search HTTP 429: Quota exceeded"),
            {},
            {"items": [video_item("v", "A")]},
            {"items": [channel_item("A")]},
        ]
        code, run = self.run_collector()
        self.assertEqual(code, 0)
        self.assertEqual([call.args[0] for call in self.api.call_args_list],
                         ["videoCategories", "search", "playlistItems", "videos", "channels"])
        self.assertEqual(run.markets["US"]["snapshots"], 1)
        self.assertIn("Discovery stopped: YouTube quota exceeded", self.connection.execute(
            "SELECT errors FROM collection_run WHERE id = ?", (run.run_id,)
        ).fetchone()[0])
        self.assertEqual(dict(db.daily_usage(self.connection, run.day)), {"search_calls": 1, "units": 4})

        self.api.reset_mock()
        self.assertEqual(self.run_collector(NOW + timedelta(hours=1))[0], 0)
        self.api.assert_not_called()

        self.api.side_effect = [{"items": []}, {"items": []}, {}, {"items": [video_item("v", "A")]}, {}]
        self.assertEqual(self.run_collector(NOW + timedelta(days=1))[0], 0)
        self.assertEqual([call.args[0] for call in self.api.call_args_list[:2]],
                         ["videoCategories", "videoCategories"])

    def test_general_unit_quota_stops_run_gracefully(self):
        self.insert_channel("A")
        self.insert_video("v")
        self.api.side_effect = yt.QuotaExceeded("videos HTTP 429")
        code, run = self.run_collector(no_search=True)
        self.assertEqual(code, 0)
        self.api.assert_called_once()
        self.assertEqual(self.api.call_args.args[0], "videos")
        self.assertEqual(run.units_today, 1)
        self.assertFalse(db.search_quota_exhausted(self.connection, run.day))
        self.assertIn("YouTube quota exceeded: videos HTTP 429", run.errors)

    def test_discovery_budget_stop_continues_to_snapshot(self):
        self.insert_channel("A", playlist="uploads-A", country="US")
        self.insert_video("v")
        self.api.side_effect = [{"items": [video_item("v", "A")]}]
        with patch.object(collect.Collection, "discover", side_effect=collect.BudgetStop("test limit")):
            code, run = self.run_collector()
        self.assertEqual(code, 0)
        self.assertEqual(run.markets["US"]["snapshots"], 1)
        self.assertIn("Discovery stopped: test limit", run.errors)

    def test_search_resumes_same_query_and_page_token_after_database_reopen(self):
        self.config.update(markets=self.config["markets"][:1], daily_search_calls=1, search_durations=["any"])
        path = self.root / "legacy.sqlite"
        with closing(sqlite3.connect(path)) as legacy, legacy:
            legacy.execute("""CREATE TABLE market_day (
                quota_day TEXT NOT NULL, market TEXT NOT NULL, categories_json TEXT,
                search_calls INTEGER NOT NULL DEFAULT 0, PRIMARY KEY (quota_day, market)
            )""")
            legacy.execute("INSERT INTO market_day VALUES (?, 'US', '[\"2\"]', 0)", (collect.quota_day(NOW),))
        self.connection = db.connect(path)
        self.addCleanup(self.connection.close)
        with self.connection:
            self.connection.execute("UPDATE market_day SET search_state_json = ?",
                                    (json.dumps({"page_tokens": {"2": "legacy-token"}}),))
        self.api.side_effect = [{"nextPageToken": "page-two"}]
        self.assertEqual(self.run_collector()[0], 0)
        self.api.assert_called_once()
        first_resource, first_params = self.api.call_args.args
        self.assertEqual(first_resource, "search")
        self.assertNotIn("pageToken", first_params)
        self.connection.close()

        self.connection = db.connect(path)
        self.addCleanup(self.connection.close)
        self.config["daily_search_calls"] = 2
        self.api.reset_mock()
        self.api.side_effect = [{}]
        self.assertEqual(self.run_collector(NOW + timedelta(hours=1))[0], 0)
        self.api.assert_called_once_with("search", dict(first_params, pageToken="page-two"), before_retry=ANY)

    def test_search_tokens_and_exhaustion_apply_per_category_and_duration(self):
        self.config.update(markets=self.config["markets"][:1], daily_search_calls=15)
        self.api.side_effect = [
            {"items": [{"id": category, "snippet": {"assignable": True}} for category in ("1", "2")]},
            {"nextPageToken": "1-medium"}, {"nextPageToken": "2-long"}, {"nextPageToken": "1-long"},
            {}, {}, {"nextPageToken": "2-medium"},
            {"nextPageToken": "1-medium-last"}, {}, {}, {}, {},
        ]
        code, run = self.run_collector()
        self.assertEqual(code, 0)
        searches = [call.args[1] for call in self.api.call_args_list if call.args[0] == "search"]
        self.assertEqual(
            [(params["videoCategoryId"], params["videoDuration"], params.get("pageToken")) for params in searches],
            [("1", "medium", None), ("2", "long", None), ("1", "long", None),
             ("2", "any", None), ("1", "any", None), ("2", "medium", None),
             ("1", "medium", "1-medium"), ("2", "long", "2-long"), ("1", "long", "1-long"),
             ("2", "medium", "2-medium"), ("1", "medium", "1-medium-last")],
        )
        self.assertEqual(run.markets["US"]["search_calls"], 11)
        self.assertIn("All category and duration searches exhausted for US", run.errors)
        self.assertIn("All category and duration searches exhausted for US", self.connection.execute(
            "SELECT errors FROM collection_run WHERE id = ?", (run.run_id,)
        ).fetchone()[0])

        self.api.reset_mock()
        code, run = self.run_collector(NOW + timedelta(hours=1))
        self.assertEqual(code, 0)
        self.api.assert_not_called()
        self.assertEqual(db.daily_usage(self.connection, run.day)["search_calls"], 11)

    def test_multiple_discovery_runs_track_a_channel_once_per_run_with_cap(self):
        self.config.update(daily_search_calls=4, max_tracked_channels=2)
        search_results = [search_hit(name.lower(), name) for name in ("A", "B", "Z")]
        resources = []

        def respond(resource, params, *, before_retry):
            resources.append(resource)
            if resource == "videoCategories":
                return {"items": [{"id": "2", "snippet": {"assignable": True}}]}
            if resource == "search":
                return {"items": search_results}
            if resource == "videos":
                return {"items": [video_item(video, video.upper()) for video in params["id"].split(",")]}
            if resource == "channels":
                return {"items": [channel_item(channel) for channel in params["id"].split(",")]}
            self.fail(f"Unexpected resource {resource}")

        self.api.side_effect = respond
        code, _ = self.run_collector()
        self.assertEqual(code, 0)
        query = "SELECT id, seen_count, tracked FROM channel ORDER BY id"
        self.assertEqual([tuple(row) for row in self.connection.execute(query)],
                         [("A", 1, 0), ("B", 1, 0), ("Z", 1, 0)])
        with self.connection:
            self.connection.execute("UPDATE channel SET seen_count = 2 WHERE id = 'Z'")
            self.connection.execute("UPDATE channel SET uploads_playlist_id = NULL")
        resources.clear()
        code, _ = self.run_collector(NOW + timedelta(days=1))
        self.assertEqual(code, 0)
        self.assertEqual([tuple(row) for row in self.connection.execute(query)],
                         [("A", 2, 1), ("B", 2, 0), ("Z", 3, 1)])
        self.assertEqual(resources[-2:], ["videos", "channels"])

    def test_country_refresh_updates_existing_channel(self):
        self.insert_channel("A", tracked=1)
        item = channel_item("A")
        item["snippet"]["country"] = "IN"
        self.api.side_effect = None
        self.api.return_value = {"items": [item]}
        run = collect.Collection(self.connection, self.config, lambda: NOW)
        run.refresh_channels()
        self.assertEqual(self.connection.execute("SELECT country FROM channel").fetchone()[0], "IN")
        self.api.assert_called_once_with("channels", {"part": "snippet,statistics,contentDetails", "id": "A"},
                                         before_retry=ANY)

    def test_country_refresh_backfills_untracked_recent_channels_once_per_day(self):
        for name in ("A", "B", "C", "D"):
            self.insert_channel(name, playlist=f"uploads-{name}", country="US" if name == "B" else None)
            published = NOW - timedelta(days=31) if name == "C" else NOW
            self.insert_video(name.lower(), channel_id=name, published=published)

        item = channel_item("A")
        item["snippet"]["country"] = "IN"
        self.api.side_effect = None
        self.api.return_value = {"items": [item, channel_item("D")]}
        collect.Collection(self.connection, self.config, lambda: NOW).refresh_channels()
        collect.Collection(self.connection, self.config, lambda: NOW).refresh_channels()

        self.api.assert_called_once_with("channels", {"part": "snippet,statistics,contentDetails", "id": "A,D"},
                                         before_retry=ANY)
        self.assertEqual([tuple(row) for row in self.connection.execute(
            "SELECT id, country FROM channel ORDER BY id"
        )], [("A", "IN"), ("B", "US"), ("C", None), ("D", None)])

    def test_market_filter_applies_to_snapshots_promotion_and_uploads(self):
        cases = (
            ("A", "US", "Latin title", "IN", 1, False),
            ("B", "US", "News हिंदी", None, 1, False),
            ("C", "US", "Latin title", None, None, True),
            ("D", "VN", "News हिंदी", "IN", 1, True),
            ("E", "VN", "News हिंदी", None, 1, True),
            ("F", "US", "Latin title", "CA", 0, False),
        )
        for name, market, title, country, language, _ in cases:
            self.insert_channel(name, count=2, playlist=f"uploads-{name}")
            self.insert_video(name.lower(), channel_id=name)
            with self.connection:
                self.connection.execute("UPDATE channel SET market = ?, country = ? WHERE id = ?",
                                        (market, country, name))
                self.connection.execute("UPDATE video SET market = ?, title = ?, lang_match = ? WHERE id = ?",
                                        (market, title, language, name.lower()))
        run = collect.Collection(self.connection, self.config, lambda: NOW)
        run.promote_channels()
        eligible = [name for name, *_, keep in cases if keep]
        self.assertEqual([row[0] for row in self.connection.execute(
            "SELECT id FROM channel WHERE tracked = 1 ORDER BY id"
        )], eligible)

        with self.connection:
            self.connection.execute("UPDATE channel SET tracked = 1")

        def respond(resource, params, *, before_retry):
            if resource == "playlistItems":
                return {"items": []}
            if resource == "videos":
                return {"items": [video_item(name, name.upper()) for name in params["id"].split(",")]}
            self.fail(f"Unexpected resource {resource}")

        self.api.side_effect = respond
        run.uploads()
        run.snapshot()
        requests = [(request.args[0], request.args[1]) for request in self.api.call_args_list]
        self.assertEqual([params["playlistId"] for resource, params in requests if resource == "playlistItems"],
                         [f"uploads-{name}" for name in eligible])
        self.assertEqual(requests[-1][1]["id"], ",".join(name.lower() for name in eligible))

    def test_upload_snapshot_refresh_order_and_daily_channel_limits(self):
        self.insert_channel("A", tracked=1, playlist="uploads-A")
        self.insert_video("live")
        self.insert_video("upcoming")

        def respond(resource, params, *, before_retry):
            if resource == "playlistItems":
                self.assertEqual(params["maxResults"], 50)
                return {"items": [
                    {"contentDetails": {"videoId": "v", "videoPublishedAt": db.timestamp(NOW)}},
                    {"contentDetails": {"videoId": "old", "videoPublishedAt": db.timestamp(NOW - timedelta(days=31))}},
                ]}
            if resource == "videos":
                self.assertEqual(params["maxHeight"], 720)
                return {"items": [video_item(video, "A", video if video in ("live", "upcoming") else "none")
                                  for video in params["id"].split(",")]}
            if resource == "channels":
                return {"items": [channel_item("A")]}
            self.fail(f"Unexpected resource {resource}")

        self.api.side_effect = respond
        code, run = self.run_collector(no_search=True)
        self.assertEqual(code, 0)
        self.assertEqual([call.args[0] for call in self.api.call_args_list], ["playlistItems", "videos", "channels"])
        self.assertEqual(self.api.call_args_list[1].args[1]["id"], "live,upcoming,v")
        self.assertEqual(run.markets["US"], dict(search_calls=0, new_videos=1, tracked_channels=1, snapshots=1))
        stored = self.connection.execute("SELECT * FROM video WHERE id = 'v'").fetchone()
        self.assertEqual((stored["is_short"], stored["duration_s"], json.loads(stored["tags_json"])), (1, 180, ["test"]))
        snapshot = self.connection.execute("SELECT video_id, views, likes, comments FROM snapshot").fetchone()
        self.assertEqual(tuple(snapshot), ("v", 24, None, 3))
        channel = self.connection.execute("SELECT hidden_subs, subscriber_count FROM channel").fetchone()
        self.assertEqual(tuple(channel), (1, None))
        self.api.reset_mock()
        self.run_collector(NOW + timedelta(hours=1), no_search=True)
        self.assertEqual([call.args[0] for call in self.api.call_args_list], ["videos"])
        self.assertEqual(self.api.call_args.args[1]["id"], "live,upcoming")
        self.api.reset_mock()
        self.run_collector(NOW + timedelta(days=1), no_search=True)
        self.assertEqual([call.args[0] for call in self.api.call_args_list], ["playlistItems", "videos", "channels"])

    def test_budget_reserves_snapshot_and_stops_across_runs(self):
        self.config["daily_unit_budget"] = 1
        self.insert_channel("A", tracked=1, playlist="uploads-A")
        self.insert_video("v")
        self.api.side_effect = None
        self.api.return_value = {"items": [video_item("v", "A")]}
        code, run = self.run_collector(no_search=True)
        self.assertEqual(code, 0)
        self.assertEqual([call.args[0] for call in self.api.call_args_list], ["videos"])
        self.assertEqual(run.units_today, 1)
        self.assertEqual(run.markets["US"]["snapshots"], 1)
        errors = self.connection.execute("SELECT errors FROM collection_run").fetchone()[0]
        self.assertIn("budget reserved for snapshots", errors)
        self.assertIn("budget reached before channels.list", errors)
        self.api.reset_mock()
        code, run = self.run_collector(NOW + timedelta(hours=1), no_search=True)
        self.assertEqual(code, 0)
        self.api.assert_not_called()
        self.assertIn("Daily unit budget reached before channels.list", run.errors)

    def test_missing_uploads_playlist_is_disabled_and_collection_continues(self):
        self.config.update(max_tracked_channels=2, daily_search_calls=0)
        self.insert_channel("A", tracked=1, playlist="uploads-A", count=10)
        self.insert_channel("B", tracked=1, playlist="uploads-B")
        self.insert_channel("C", playlist="uploads-C", count=5)
        self.insert_video("a", channel_id="A")
        self.api.side_effect = [
            yt.APIError("playlistItems HTTP 404", status=404),
            {"items": [{"contentDetails": {"videoId": "b", "videoPublishedAt": db.timestamp(NOW)}}]},
            {"items": [video_item("a", "A"), video_item("b", "B")]},
            {"items": [channel_item("A"), channel_item("B")]},
        ]
        code, run = self.run_collector(no_search=True)
        self.assertEqual(code, 0)
        self.assertEqual(run.units_today, 4)
        self.assertEqual(run.markets["US"]["snapshots"], 2)
        self.assertIn("Uploads disabled for channel A (playlistItems HTTP 404)", run.errors)
        self.assertEqual([tuple(row) for row in self.connection.execute(
            "SELECT channel_id, uploads_checked FROM channel_day ORDER BY channel_id"
        )], [("A", 1), ("B", 1)])
        self.assertEqual(tuple(self.connection.execute(
            "SELECT tracked, uploads_playlist_id FROM channel WHERE id = 'A'"
        ).fetchone()), (0, None))

        self.api.reset_mock()
        self.api.side_effect = [{}, {}, {"items": [video_item("a", "A"), video_item("b", "B")]},
                                {"items": [channel_item(id_) for id_ in "ABC"]}]
        self.assertEqual(self.run_collector(NOW + timedelta(days=1))[0], 0)
        playlists = [call.args[1]["playlistId"] for call in self.api.call_args_list
                     if call.args[0] == "playlistItems"]
        self.assertEqual(playlists, ["uploads-C", "uploads-B"])
        self.assertEqual([tuple(row) for row in self.connection.execute(
            "SELECT id, tracked, uploads_playlist_id FROM channel ORDER BY id"
        )], [("A", 0, None), ("B", 1, "uploads-B"), ("C", 1, "uploads-C")])

    def test_non_quota_error_limit_stops_after_the_eleventh_attempt(self):
        for index in range(12):
            self.insert_channel(f"c{index:02}", tracked=1, playlist=f"uploads-{index}")
        self.insert_video("pending", channel_id="c00")
        self.api.side_effect = yt.APIError("playlistItems HTTP 403", status=403)

        code, run = self.run_collector(no_search=True)
        self.assertEqual(code, 1)
        self.assertEqual(self.api.call_count, 11)
        self.assertEqual(run.units_today, 11)
        self.assertEqual(run.markets["US"]["tracked_channels"], 1)
        self.assertEqual(run.markets["US"]["snapshots"], 0)
        note = "Collection stopped after 11 non-quota API errors (limit: 10)"
        self.assertIn(note, self.connection.execute(
            "SELECT errors FROM collection_run WHERE id = ?", (run.run_id,)
        ).fetchone()[0])

    def test_snapshot_continues_after_a_non_quota_batch_error(self):
        self.insert_channel("A", playlist="uploads-A", country="US")
        for index in range(51):
            self.insert_video(f"v{index:02}")
        self.api.side_effect = [yt.APIError("videos HTTP 500", status=500),
                                {"items": [video_item("v50", "A")]}]

        code, run = self.run_collector(no_search=True)
        self.assertEqual(code, 0)
        self.assertEqual(run.units_today, 2)
        self.assertEqual(run.errors, ["videos HTTP 500"])
        self.assertEqual(self.api.call_args.args[1]["id"], "v50")
        self.assertEqual(self.connection.execute("SELECT video_id FROM snapshot").fetchone()[0], "v50")
        self.assertEqual(self.connection.execute("SELECT COUNT(*) FROM video").fetchone()[0], 51)

    def test_discovery_continues_after_category_and_search_errors(self):
        self.config["daily_search_calls"] = 6
        self.api.side_effect = [
            yt.APIError("videoCategories HTTP 500", status=500),
            {"items": [{"id": "2", "snippet": {"assignable": True}}]},
            yt.APIError("search HTTP 500", status=500),
            {},
        ]
        code, run = self.run_collector()
        self.assertEqual(code, 0)
        self.assertEqual(run.errors, ["videoCategories HTTP 500", "search HTTP 500"])
        self.assertEqual(run.units_today, 2)
        self.assertEqual(run.markets["VN"]["search_calls"], 2)
        self.assertEqual([(call.args[0], call.args[1]["regionCode"]) for call in self.api.call_args_list],
                         [("videoCategories", "US"), ("videoCategories", "VN"), ("search", "VN"), ("search", "VN")])
        self.assertNotEqual(self.api.call_args_list[2].args[1]["videoDuration"],
                            self.api.call_args_list[3].args[1]["videoDuration"])

    def test_channel_refresh_continues_after_a_non_quota_batch_error(self):
        for index in range(51):
            self.insert_channel(f"c{index:02}", tracked=1)
        self.api.side_effect = [yt.APIError("channels HTTP 500", status=500),
                                {"items": [channel_item("c50")]}]

        code, run = self.run_collector(no_search=True)
        self.assertEqual(code, 0)
        self.assertEqual(run.units_today, 2)
        self.assertEqual(run.errors, ["channels HTTP 500"])
        self.assertEqual(self.api.call_args.args[1]["id"], "c50")
        self.assertEqual([tuple(row) for row in self.connection.execute(
            "SELECT channel_id, refreshed FROM channel_day"
        )], [("c50", 1)])

    def test_snapshot_skips_recent_videos_using_the_latest_snapshot(self):
        del self.config["min_snapshot_interval_hours"]
        self.insert_channel("A", playlist="uploads-A", country="US")
        for video in ("recent", "boundary", "due"):
            self.insert_video(video)
        self.insert_snapshot("recent", NOW - timedelta(days=1))
        self.insert_snapshot("recent", NOW - timedelta(hours=1))
        self.insert_snapshot("boundary", NOW - timedelta(hours=2))
        self.insert_snapshot("due", NOW - timedelta(hours=2, seconds=1))
        self.api.side_effect = [{"items": [video_item("due", "A")]}]

        self.assertEqual(self.run_collector(no_search=True)[0], 0)
        self.api.assert_called_once()
        self.assertEqual(self.api.call_args.args[1]["id"], "due")

    def test_language_metadata_and_future_snapshot_exclusion(self):
        self.insert_channel("A", playlist="uploads-A", country="US")
        languages = {
            "match": {"defaultAudioLanguage": "fr", "defaultLanguage": "EN-US"},
            "mismatch": {"defaultAudioLanguage": "vi-VN"},
            "unknown": {},
        }
        for video in languages:
            self.insert_video(video)

        def respond(resource, params, *, before_retry):
            self.assertEqual(resource, "videos")
            items = [video_item(video, "A") for video in params["id"].split(",")]
            for item in items:
                item["snippet"].update(languages[item["id"]])
            return {"items": items}

        self.api.side_effect = respond
        code, first = self.run_collector(no_search=True)
        self.assertEqual(code, 0)
        self.assertEqual(first.markets["US"]["snapshots"], 3)
        rows = self.connection.execute(
            "SELECT id, default_audio_language, default_language, lang_match FROM video ORDER BY id"
        )
        self.assertEqual([tuple(row) for row in rows],
                         [("match", "fr", "EN-US", 1), ("mismatch", "vi-VN", None, 0),
                          ("unknown", None, None, None)])

        # A pre-classified mismatch is skipped even if it has never had a snapshot.
        self.insert_video("never-snapshotted")
        self.connection.execute("UPDATE video SET lang_match = 0 WHERE id = 'never-snapshotted'")
        self.connection.commit()
        self.api.reset_mock()
        self.assertEqual(self.run_collector(NOW + timedelta(hours=3), no_search=True)[0], 0)
        self.api.assert_called_once()
        self.assertEqual(self.api.call_args.args[1]["id"], "match,unknown")
        counts = self.connection.execute("SELECT video_id, COUNT(*) FROM snapshot GROUP BY video_id")
        self.assertEqual([tuple(row) for row in counts], [("match", 2), ("mismatch", 1), ("unknown", 2)])
        purge_counts = self.connection.execute("SELECT purge_json FROM collection_run WHERE id = ?",
                                               (first.run_id,)).fetchone()[0]
        self.assertEqual(json.loads(purge_counts), dict(snapshots=0, videos=0, channels=0, out=0, evidence=0))

    def test_snapshot_budget_prioritizes_oldest_and_picks_up_remaining_after_reset(self):
        self.config["daily_unit_budget"] = 1
        self.insert_channel("A", playlist="uploads-A")
        for index in range(52):
            video = f"v{index:02}"
            self.insert_video(video)
            if index < 51:
                self.insert_snapshot(video, NOW - timedelta(days=1, minutes=index if index >= 2 else 0))

        def respond(resource, params, *, before_retry):
            self.assertEqual(resource, "videos")
            return {"items": [video_item(video, "A") for video in params["id"].split(",")]}

        self.api.side_effect = respond
        before_reset = NOW + timedelta(hours=11, minutes=59)
        code, first = self.run_collector(before_reset, no_search=True)
        self.assertEqual(code, 0)
        self.assertEqual(first.units_today, 1)
        self.api.assert_called_once()
        expected = ["v51"] + [f"v{index:02}" for index in range(50, 1, -1)]
        self.assertEqual(self.api.call_args.args[1]["id"].split(","), expected)
        self.assertEqual(first.markets["US"]["snapshots"], 50)

        self.api.reset_mock()
        code, second = self.run_collector(before_reset + timedelta(minutes=1), no_search=True)
        self.assertEqual(code, 0)
        self.assertNotEqual(second.day, first.day)
        self.assertEqual(second.units_today, 1)
        self.api.assert_called_once()
        self.assertEqual(self.api.call_args.args[1]["id"], "v00,v01")
        self.assertEqual(second.markets["US"]["snapshots"], 2)

    def test_upload_reservation_only_counts_due_snapshots(self):
        self.config.update(daily_unit_budget=2, min_snapshot_interval_hours=3)
        self.insert_channel("A", tracked=1, playlist="uploads-A")
        self.insert_video("recent")
        self.insert_snapshot("recent", NOW - timedelta(hours=2, minutes=30))
        self.api.side_effect = [
            {"items": [{"contentDetails": {"videoId": "new", "videoPublishedAt": db.timestamp(NOW)}}]},
            {"items": [video_item("new", "A")]},
        ]

        code, run = self.run_collector(no_search=True)
        self.assertEqual(code, 0)
        self.assertEqual([call.args[0] for call in self.api.call_args_list], ["playlistItems", "videos"])
        self.assertEqual(self.api.call_args.args[1]["id"], "new")
        self.assertEqual(run.units_today, 2)

    def test_missing_video_removes_its_snapshots(self):
        self.insert_video("deleted")
        self.insert_snapshot("deleted", NOW - timedelta(days=1))
        self.api.side_effect = None
        self.api.return_value = {"items": []}
        code, _ = self.run_collector(no_search=True)
        self.assertEqual(code, 0)
        self.assertEqual(self.connection.execute("SELECT COUNT(*) FROM video").fetchone()[0], 0)
        self.assertEqual(self.connection.execute("SELECT COUNT(*) FROM snapshot").fetchone()[0], 0)

    def test_failed_snapshot_batch_preserves_earlier_batches_and_units(self):
        for index in range(52):
            self.insert_video(f"v{index:02}")

        def respond(resource, params, *, before_retry):
            self.assertEqual(resource, "videos")
            ids = params["id"].split(",")
            items = [video_item(video_id, "A") for video_id in ids]
            if "v51" in ids:
                del items[-1]["contentDetails"]
            return {"items": items}

        self.api.side_effect = respond
        code, run = self.run_collector(no_search=True)
        self.assertEqual(code, 1)
        self.assertEqual(run.units_today, 2)
        self.assertEqual(run.markets["US"]["snapshots"], 50)
        self.assertEqual(self.connection.execute("SELECT COUNT(*) FROM snapshot").fetchone()[0], 50)

    def test_purge_rows_and_selected_old_files(self):
        older = NOW - timedelta(days=31)
        newer = NOW - timedelta(days=29)
        self.insert_channel("old", tracked=1, fetched=older)
        self.insert_channel("recent", fetched=newer)
        self.insert_video("stale", published=newer, fetched=older)
        self.insert_video("old", published=older)
        self.insert_video("recent", published=newer, fetched=newer)
        self.insert_snapshot("stale")
        self.insert_snapshot("old")
        self.insert_snapshot("recent", older)
        self.insert_snapshot("recent", newer)
        with self.connection:
            self.connection.executemany(
                "INSERT INTO market_day (quota_day, market, search_state_json) VALUES (?, 'US', ?)",
                ((collect.quota_day(ts), '{"page_tokens":{"2":"next"}}') for ts in (older, newer)),
            )
        files = {
            "out/old.md": older, "out/nested/recent.html": newer,
            "runs/first/deep/evidence.md": older, "runs/second/evidence.md": newer,
            "runs/first/other.md": older, "other/evidence.md": older,
        }
        for name, mtime in files.items():
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("test", encoding="utf-8")
            os.utime(path, (mtime.timestamp(), mtime.timestamp()))
        self.assertEqual(purge.purge(self.connection, NOW, self.root),
                         dict(snapshots=3, videos=2, channels=1, out=1, evidence=1))
        for table in ("video", "channel", "snapshot"):
            column = "video_id" if table == "snapshot" else "id"
            self.assertEqual([row[0] for row in self.connection.execute(f"SELECT {column} FROM {table}")],
                             ["recent"])
        self.assertEqual([row[0] for row in self.connection.execute("SELECT quota_day FROM market_day")],
                         [collect.quota_day(newer)])
        deleted = {"out/old.md", "runs/first/deep/evidence.md"}
        for name in files:
            self.assertEqual((self.root / name).exists(), name not in deleted, name)
