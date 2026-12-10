"""Discover and snapshot public YouTube videos in the configured markets."""

import argparse
from contextlib import closing, contextmanager
from datetime import UTC, datetime, timedelta, timezone
from fractions import Fraction
from itertools import batched
import json
import sqlite3
import sys

if __package__:
    from . import db, purge, scope
    from .yt import APIError, QuotaExceeded, api_get, duration_seconds, is_short
else:
    import db
    import purge
    import scope
    from yt import APIError, QuotaExceeded, api_get, duration_seconds, is_short


SNAPSHOT_CANDIDATES = """FROM video v LEFT JOIN channel c ON c.id = v.channel_id
    WHERE v.published_at >= ?
    AND NOT EXISTS (SELECT 1 FROM snapshot WHERE video_id = v.id AND ts >= ?)
    AND {scope}
"""


def pacific_time(value):
    """Apply the U.S. Pacific DST rule using the UTC transition instants."""
    utc = value.astimezone(UTC)
    march = datetime(utc.year, 3, 1, 10, tzinfo=UTC)
    november = datetime(utc.year, 11, 1, 9, tzinfo=UTC)
    spring = march + timedelta(days=(6 - march.weekday()) % 7 + 7)
    fall = november + timedelta(days=(6 - november.weekday()) % 7)
    return utc.astimezone(timezone(timedelta(hours=-7 if spring <= utc < fall else -8)))


def quota_day(value):
    return pacific_time(value).date().isoformat()


def search_limits(markets, daily_calls):
    """Allocate whole call counts by largest remainder, breaking ties in config order."""
    shares = [Fraction(str(market["search_share"])) for market in markets]
    quotas = [daily_calls * share / sum(shares) for share in shares]
    limits = [int(quota) for quota in quotas]
    order = sorted(range(len(markets)), key=lambda index: limits[index] - quotas[index])
    for index in order[:daily_calls - sum(limits)]:
        limits[index] += 1
    return {market["id"]: limit for market, limit in zip(markets, limits)}


class BudgetStop(RuntimeError):
    """Local quota accounting stopped a request."""


class APIErrorLimit(RuntimeError):
    """Too many YouTube requests failed in one run."""


class Collection:
    def __init__(self, connection, config, clock):
        self.connection = connection
        self.config = config
        self.clock = clock
        self.started = clock()
        self.day = quota_day(self.started)
        self.ts = db.timestamp(self.started)
        self.cutoff = db.timestamp(self.started - db.RETENTION)
        self.snapshot_cutoff = db.timestamp(
            self.started - timedelta(hours=config.get("min_snapshot_interval_hours", 2))
        )
        self.limits = search_limits(config["markets"], config["daily_search_calls"])
        self.market_languages = {
            market["id"]: market["relevanceLanguage"].lower() for market in config["markets"]
        }
        self.excluded_countries = scope.excluded_countries(config)
        video_scope, params = scope.video_scope(self.excluded_countries, own="c.own")
        self.snapshot_candidates = SNAPSHOT_CANDIDATES.format(scope=video_scope)
        self.snapshot_params = (self.cutoff, self.snapshot_cutoff, *params)
        self.unit_budget = config["daily_unit_budget"]
        self.seen_channels = set()
        self.errors = []
        self.api_error_count = 0
        self.purge_counts = None
        self.markets = {
            market["id"]: dict(search_calls=0, new_videos=0, tracked_channels=0, snapshots=0)
            for market in config["markets"]
        }

        with db.write_batch(connection):
            previous = connection.execute(
                """SELECT started_at, finished_at FROM collection_run
                   ORDER BY started_at DESC, id DESC LIMIT 1"""
            ).fetchone()
            gap = self.started - datetime.fromisoformat(previous["started_at"]) if previous else timedelta()
            notes = f"{gap.total_seconds() / 3600:.1f} hours since previous run" if (
                gap > timedelta(hours=6)
            ) else None
            self.previous_run_error = None
            if previous and previous["finished_at"] is None and gap > timedelta(hours=1):
                self.previous_run_error = (
                    f"Previous run started {previous['started_at']} did not finish (killed or crashed)"
                )
            self.run_id = connection.execute(
                """INSERT INTO collection_run (started_at, quota_day, gaps_note, errors)
                   VALUES (?, ?, ?, ?)""",
                (self.ts, self.day, notes, self.previous_run_error),
            ).lastrowid

    @contextmanager
    def batch(self):
        # Keep the quota check, attempted call and any resulting data in the
        # same transaction. Rejected requests and unusable responses still cost quota.
        error = None
        self.response_pending = False
        before = {
            market: (counts["new_videos"], counts["snapshots"])
            for market, counts in self.markets.items()
        }
        with db.write_batch(self.connection):
            try:
                yield
            except Exception as exc:
                if self.response_pending:
                    self.connection.execute("ROLLBACK TO api_response")
                    for market, (videos, snapshots) in before.items():
                        self.markets[market].update(new_videos=videos, snapshots=snapshots)
                elif not isinstance(exc, (APIError, BudgetStop)):
                    raise
                error = exc
        if isinstance(error, APIError) and not isinstance(error, QuotaExceeded):
            self.errors.append(str(error))
            self.api_error_count += 1
            if self.api_error_count > 10:
                raise APIErrorLimit("Collection stopped after 11 non-quota API errors (limit: 10)")
        elif error is not None:
            raise error

    def charge_request(self, resource, market):
        if quota_day(self.clock()) != self.day:
            raise BudgetStop("Pacific quota day changed during collection")
        usage = db.daily_usage(self.connection, self.day)
        if resource == "search":
            if usage["search_calls"] >= self.config["daily_search_calls"]:
                raise BudgetStop("Daily search call budget reached")
            self.connection.execute(
                "UPDATE collection_run SET search_calls = search_calls + 1 WHERE id = ?",
                (self.run_id,),
            )
            self.connection.execute(
                "UPDATE market_day SET search_calls = search_calls + 1 WHERE quota_day = ? AND market = ?",
                (self.day, market),
            )
            self.markets[market]["search_calls"] += 1
        else:
            if usage["units"] >= self.unit_budget:
                raise BudgetStop(f"Daily unit budget reached before {resource}.list")
            self.connection.execute(
                "UPDATE collection_run SET units = units + 1 WHERE id = ?", (self.run_id,)
            )

    def request(self, resource, params, market=None):
        def charge_retry():
            if resource == "search":
                calls = self.connection.execute(
                    "SELECT search_calls FROM market_day WHERE quota_day = ? AND market = ?",
                    (self.day, market),
                ).fetchone()["search_calls"]
                if calls >= self.limits[market]:
                    return False
            self.charge_request(resource, market)

        self.charge_request(resource, market)
        response = api_get(resource, params, before_retry=charge_retry)
        self.connection.execute("SAVEPOINT api_response")
        self.response_pending = True
        return response

    def add_video(self, video_id, channel_id, market, published_at):
        if published_at < self.cutoff:
            return
        inserted = self.connection.execute(
            """INSERT INTO video (id, channel_id, market, published_at, fetched_at)
               VALUES (?, ?, ?, ?, ?) ON CONFLICT(id) DO NOTHING""",
            (video_id, channel_id, market, published_at, self.ts),
        ).rowcount
        self.markets[market]["new_videos"] += inserted

    def track_own_channel(self):
        """Resolve the configured handle once per run, charging the normal quota."""
        own = self.config.get("own_channel")
        if own is None:
            return
        with self.batch():
            channel_id = own["channel"]
            if not channel_id.startswith("UC"):
                response = self.request("channels", {"part": "id", "forHandle": channel_id})
                items = response.get("items", [])
                if not items:
                    self.errors.append(f"Own channel not found: {channel_id}")
                    return
                channel_id = items[0]["id"]
            self.connection.execute("UPDATE channel SET own = 0 WHERE id <> ?", (channel_id,))
            self.connection.execute(
                """INSERT INTO channel (id, market, first_seen, fetched_at, own, tracked)
                   VALUES (?, ?, ?, ?, 1, 1) ON CONFLICT(id) DO UPDATE
                   SET own = 1, tracked = 1, market = excluded.market""",
                (channel_id, own["market"], self.ts, self.ts),
            )

    def discover(self):
        published_after = db.timestamp(self.started - timedelta(days=7))
        durations = self.config.get("search_durations", ("medium", "long", "any"))
        for market in self.config["markets"]:
            market_id = market["id"]
            limit = self.limits[market_id]
            while limit:
                loading_categories = False
                with self.batch():
                    usage = db.daily_usage(self.connection, self.day)
                    if (
                        usage["search_calls"] >= self.config["daily_search_calls"]
                        or db.search_quota_exhausted(self.connection, self.day)
                    ):
                        return
                    progress = self.connection.execute(
                        "SELECT * FROM market_day WHERE quota_day = ? AND market = ?",
                        (self.day, market_id),
                    ).fetchone()
                    calls = progress["search_calls"] if progress else 0
                    if calls >= limit:
                        break
                    if progress is None:
                        if usage["units"] >= self.unit_budget:
                            self.errors.append(
                                f"Daily unit budget reached before {market_id} videoCategories.list"
                            )
                            break
                        loading_categories = True
                        response = self.request("videoCategories", {
                            "part": "snippet", "regionCode": market["regionCode"],
                        })
                        categories = sorted({
                            item["id"] for item in response.get("items", [])
                            if item["snippet"].get("assignable")
                        })
                        self.connection.execute(
                            "INSERT INTO market_day (quota_day, market, categories_json) VALUES (?, ?, ?)",
                            (self.day, market_id, json.dumps(categories)),
                        )
                        continue
                    categories = json.loads(progress["categories_json"])
                    if not categories:
                        self.errors.append(f"No assignable video categories for {market_id}")
                        break
                    state = json.loads(progress["search_state_json"])
                    page_tokens = state.setdefault("page_tokens", {})
                    state.setdefault("published_after", published_after)
                    # Shift the duration on each category lap to visit every pair,
                    # even when the number of categories is a multiple of durations.
                    queries = [
                        (category, durations[(lap + index) % len(durations)])
                        for lap in range(len(durations))
                        for index, category in enumerate(categories)
                    ]
                    for offset in range(len(queries)):
                        index = (state.get("next_query_index", calls) + offset) % len(queries)
                        category, duration = queries[index]
                        token_key = f"{category}:{duration}"
                        if token_key not in page_tokens or page_tokens[token_key] is not None:
                            break
                    else:
                        self.errors.append(f"All category and duration searches exhausted for {market_id}")
                        break
                    # Advance with the charged attempt. Keep the old token if the request fails.
                    state["next_query_index"] = (index + 1) % len(queries)
                    self.save_search_state(market_id, state)
                    params = {
                        # The snippet supplies the channel ID and publication date.
                        "part": "id,snippet",
                        "type": "video",
                        "regionCode": market["regionCode"],
                        "relevanceLanguage": market["relevanceLanguage"],
                        "videoCategoryId": category,
                        "videoDuration": duration,
                        "publishedAfter": state["published_after"],
                        "order": "viewCount",
                        "maxResults": 50,
                    }
                    if token_key in page_tokens:
                        params["pageToken"] = page_tokens[token_key]
                    try:
                        response = self.request("search", params, market_id)
                    except QuotaExceeded as exc:
                        self.connection.execute(
                            "UPDATE collection_run SET search_exhausted = 1 WHERE id = ?",
                            (self.run_id,),
                        )
                        self.errors.append(f"Discovery stopped: YouTube quota exceeded: {exc}")
                        return
                    for item in response.get("items", []):
                        snippet = item["snippet"]
                        channel_id = snippet["channelId"]
                        if channel_id not in self.seen_channels:
                            self.connection.execute(
                                """INSERT INTO channel
                                       (id, title, market, first_seen, seen_count, fetched_at)
                                   VALUES (?, ?, ?, ?, 1, ?)
                                   ON CONFLICT(id) DO UPDATE SET seen_count = seen_count + 1""",
                                (channel_id, snippet.get("channelTitle"), market_id, self.ts, self.ts),
                            )
                            self.seen_channels.add(channel_id)
                        self.add_video(
                            item["id"]["videoId"], channel_id, market_id,
                            db.normalize_timestamp(snippet["publishedAt"]),
                        )
                    page_tokens[token_key] = response.get("nextPageToken") or None
                    self.save_search_state(market_id, state)
                    if all(page_tokens.get(f"{category}:{duration}", "") is None
                           for category, duration in queries):
                        self.errors.append(f"All category and duration searches exhausted for {market_id}")
                        break
                if loading_categories:
                    # A failed category request leaves this market without search queries.
                    break

    def save_search_state(self, market_id, state):
        self.connection.execute(
            "UPDATE market_day SET search_state_json = ? WHERE quota_day = ? AND market = ?",
            (json.dumps(state), self.day, market_id),
        )

    def tracking_scope(self):
        country_scope, country_params = scope.market_scope(
            self.excluded_countries, market="c.market", country="c.country"
        )
        video_scope, video_params = scope.video_scope(self.excluded_countries, own="c.own")
        recent = "v.channel_id = c.id AND v.market = c.market AND v.published_at >= ?"
        # Channels without recent videos can still be checked for new uploads.
        return f"""(c.own = 1 OR ({country_scope} AND (
            NOT EXISTS (SELECT 1 FROM video v WHERE {recent})
            OR EXISTS (SELECT 1 FROM video v WHERE {recent} AND {video_scope})
        )))""", (*country_params, self.cutoff, self.cutoff, *video_params)

    def promote_channels(self):
        tracking_scope, params = self.tracking_scope()
        with db.write_batch(self.connection):
            # A checked but untracked channel with no playlist had its uploads disabled.
            self.connection.execute(
                f"""UPDATE channel SET tracked = 1 WHERE id IN (
                       SELECT id FROM channel c WHERE own = 0 AND tracked = 0 AND seen_count >= ?
                       AND {tracking_scope}
                       AND (uploads_playlist_id IS NOT NULL OR id NOT IN (
                           SELECT channel_id FROM channel_day WHERE uploads_checked = 1
                       ))
                       ORDER BY seen_count DESC, first_seen, id
                       LIMIT MAX(0, ? - (SELECT COUNT(*) FROM channel WHERE tracked = 1 AND own = 0))
                   )""",
                (self.config["track_after_seen"], *params, self.config["max_tracked_channels"]),
            )

    def uploads(self):
        tracking_scope, params = self.tracking_scope()
        channels = self.connection.execute(
            f"""SELECT id, market, uploads_playlist_id FROM channel c
                WHERE tracked = 1 AND uploads_playlist_id IS NOT NULL AND {tracking_scope}
                ORDER BY seen_count DESC, id""",
            params,
        ).fetchall()
        for channel in channels:
            with self.batch():
                done = self.connection.execute(
                    "SELECT uploads_checked FROM channel_day WHERE quota_day = ? AND channel_id = ?",
                    (self.day, channel["id"]),
                ).fetchone()
                if done and done["uploads_checked"]:
                    continue
                videos = self.connection.execute(
                    f"SELECT COUNT(*) {self.snapshot_candidates}", self.snapshot_params
                ).fetchone()[0]
                remaining = self.unit_budget - db.daily_usage(self.connection, self.day)["units"]
                # One playlist page can add up to 50 IDs to the snapshot queue.
                if remaining < 1 + (videos + 50 + 49) // 50:
                    self.errors.append("Daily unit budget reserved for snapshots; stopped checking uploads")
                    return
                error = None
                try:
                    response = self.request("playlistItems", {
                        "part": "contentDetails",
                        "maxResults": 50,
                        "playlistId": channel["uploads_playlist_id"],
                    })
                except QuotaExceeded:
                    raise
                except APIError as exc:
                    if exc.status not in (403, 404):
                        raise
                    self.connection.execute(
                        "UPDATE channel SET tracked = 0, uploads_playlist_id = NULL WHERE id = ?",
                        (channel["id"],),
                    )
                    error = APIError(
                        f"Uploads disabled for channel {channel['id']} (playlistItems HTTP {exc.status})",
                        status=exc.status,
                    )
                else:
                    for item in response.get("items", []):
                        details = item["contentDetails"]
                        if details.get("videoPublishedAt"):
                            self.add_video(
                                details["videoId"], channel["id"], channel["market"],
                                db.normalize_timestamp(details["videoPublishedAt"]),
                            )
                self.connection.execute(
                    """INSERT INTO channel_day (quota_day, channel_id, uploads_checked)
                       VALUES (?, ?, 1) ON CONFLICT DO UPDATE SET uploads_checked = 1""",
                    (self.day, channel["id"]),
                )
                if error is not None:
                    raise error

    def snapshot(self):
        videos = self.connection.execute(
            f"""SELECT v.id, v.market {self.snapshot_candidates}
                ORDER BY (SELECT MAX(ts) FROM snapshot WHERE video_id = v.id), v.id""",
            self.snapshot_params,
        ).fetchall()
        for candidates in batched(videos, 50):
            with self.batch():
                # Another run may have snapshotted or removed a candidate since selection.
                placeholders = ",".join("?" for _ in candidates)
                eligible = {row[0] for row in self.connection.execute(
                    f"SELECT v.id {self.snapshot_candidates} AND v.id IN ({placeholders})",
                    (*self.snapshot_params, *(video["id"] for video in candidates)),
                )}
                batch = [video for video in candidates if video["id"] in eligible]
                if not batch:
                    continue
                response = self.request("videos", {
                    "part": "snippet,contentDetails,statistics,player,topicDetails",
                    "maxHeight": 720,
                    "id": ",".join(video["id"] for video in batch),
                })
                items = {item["id"]: item for item in response.get("items", [])}
                for video in batch:
                    item = items.get(video["id"])
                    if item is None:
                        self.connection.execute("DELETE FROM video WHERE id = ?", (video["id"],))
                    else:
                        self.save_snapshot(video, item)

    def save_snapshot(self, video, item):
        snippet = item["snippet"]
        live = snippet.get("liveBroadcastContent", "none")
        published_at = db.normalize_timestamp(snippet["publishedAt"])
        if published_at < self.cutoff:
            self.connection.execute("DELETE FROM video WHERE id = ?", (video["id"],))
            return
        audio_language = snippet.get("defaultAudioLanguage")
        default_language = snippet.get("defaultLanguage")
        primary_languages = {
            value.split("-", 1)[0].lower() for value in (audio_language, default_language) if value
        }
        market_language = self.market_languages.get(video["market"])
        lang_match = int(market_language in primary_languages) if primary_languages else None
        if live in ("live", "upcoming"):
            self.connection.execute(
                """UPDATE video SET live_content = ?, published_at = ?, default_audio_language = ?,
                       default_language = ?, lang_match = ? WHERE id = ?""",
                (live, published_at, audio_language, default_language, lang_match, video["id"]),
            )
            return
        duration = duration_seconds(item["contentDetails"]["duration"])
        player = item.get("player", {})
        width = player.get("embedWidth")
        height = player.get("embedHeight")
        width = int(width) if width is not None else None
        height = int(height) if height is not None else None
        self.connection.execute(
            """UPDATE video SET channel_id = ?, title = ?, tags_json = ?, published_at = ?,
                   duration_s = ?, category_id = ?, topic_categories_json = ?, live_content = ?,
                   embed_w = ?, embed_h = ?, is_short = ?, fetched_at = ?,
                   default_audio_language = ?, default_language = ?, lang_match = ?
               WHERE id = ?""",
            (
                snippet["channelId"], snippet.get("title"),
                json.dumps(snippet.get("tags", []), ensure_ascii=False),
                published_at, duration, snippet.get("categoryId"),
                json.dumps(item.get("topicDetails", {}).get("topicCategories", [])),
                live, width, height, int(is_short(duration, width, height)), self.ts,
                audio_language, default_language, lang_match, video["id"],
            ),
        )
        stats = item.get("statistics", {})
        inserted = self.connection.execute(
            """INSERT INTO snapshot (video_id, ts, views, likes, comments) VALUES (?, ?, ?, ?, ?)
               ON CONFLICT DO NOTHING""",
            (video["id"], self.ts, stats.get("viewCount"), stats.get("likeCount"), stats.get("commentCount")),
        ).rowcount
        self.markets[video["market"]]["snapshots"] += inserted

    def refresh_channels(self):
        channels = self.connection.execute(
            """SELECT id, market FROM channel WHERE tracked = 1
               OR ((uploads_playlist_id IS NULL OR country IS NULL)
                   AND EXISTS (SELECT 1 FROM video WHERE channel_id = channel.id AND published_at >= ?))
               UNION ALL
               SELECT channel_id, MIN(market) FROM video
               WHERE published_at >= ? AND NOT EXISTS (SELECT 1 FROM channel WHERE id = video.channel_id)
               GROUP BY channel_id
               ORDER BY 1""",
            (self.cutoff, self.cutoff),
        ).fetchall()
        for batch in batched(channels, 50):
            with self.batch():
                ids = {channel["id"]: channel["market"] for channel in batch}
                refreshed = self.connection.execute(
                    f"""SELECT channel_id FROM channel_day WHERE quota_day = ? AND refreshed = 1
                        AND channel_id IN ({','.join('?' for _ in ids)})""",
                    (self.day, *ids),
                )
                for row in refreshed:
                    ids.pop(row["channel_id"])
                if not ids:
                    continue
                response = self.request("channels", {
                    "part": "snippet,statistics,contentDetails", "id": ",".join(ids),
                })
                for item in response.get("items", []):
                    stats = item.get("statistics", {})
                    snippet = item["snippet"]
                    playlist = item.get("contentDetails", {}).get("relatedPlaylists", {}).get("uploads")
                    self.connection.execute(
                        """INSERT INTO channel (
                               id, title, subscriber_count, hidden_subs, uploads_playlist_id,
                               market, first_seen, fetched_at, country
                           ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                           ON CONFLICT(id) DO UPDATE SET title = excluded.title,
                               subscriber_count = excluded.subscriber_count, hidden_subs = excluded.hidden_subs,
                               uploads_playlist_id = CASE WHEN channel.tracked = 0
                                   AND channel.uploads_playlist_id IS NULL AND EXISTS (
                                       SELECT 1 FROM channel_day WHERE channel_id = channel.id AND uploads_checked = 1
                                   ) THEN NULL ELSE excluded.uploads_playlist_id END,
                               fetched_at = excluded.fetched_at, country = excluded.country""",
                        (
                            item["id"], snippet.get("title"), stats.get("subscriberCount"),
                            int(stats.get("hiddenSubscriberCount", False)), playlist,
                            ids[item["id"]], self.ts, self.ts, snippet.get("country"),
                        ),
                    )
                self.connection.executemany(
                    """INSERT INTO channel_day (quota_day, channel_id, refreshed)
                       VALUES (?, ?, 1) ON CONFLICT DO UPDATE SET refreshed = 1""",
                    ((self.day, channel_id) for channel_id in ids),
                )

    def run(self, *, no_search, root):
        exit_code = 0
        try:
            self.track_own_channel()
            if self.config.get("own_channel") is not None:
                self.refresh_channels()
            if not no_search:
                try:
                    self.discover()
                except BudgetStop as exc:
                    self.errors.append(f"Discovery stopped: {exc}")
                finally:
                    self.promote_channels()
            self.uploads()
            self.snapshot()
            self.refresh_channels()
        except QuotaExceeded as exc:
            self.errors.append(f"YouTube quota exceeded: {exc}")
        except BudgetStop as exc:
            self.errors.append(str(exc))
        except APIErrorLimit as exc:
            self.errors.append(str(exc))
            exit_code = 1
        except KeyboardInterrupt:
            self.errors.append("Collection interrupted")
            exit_code = 130
        except (APIError, KeyError, OSError, OverflowError, TypeError, ValueError, sqlite3.Error) as exc:
            self.errors.append(f"Collection failed: {exc}")
            exit_code = 1
        finally:
            try:
                self.purge_counts = purge.purge(self.connection, self.clock(), root)
            except (OSError, sqlite3.Error) as exc:
                self.errors.append(f"Purge failed: {exc}")
                if exit_code == 0:
                    exit_code = 1
            finally:
                if self.previous_run_error:
                    if exit_code == 0:
                        self.errors.append(self.previous_run_error)
                        exit_code = 3
                    else:
                        self.errors.insert(0, self.previous_run_error)
                with db.write_batch(self.connection):
                    self.connection.execute(
                        "UPDATE collection_run SET finished_at = ?, errors = ?, purge_json = ? WHERE id = ?",
                        (
                            db.timestamp(self.clock()), "\n".join(self.errors) or None,
                            json.dumps(self.purge_counts) if self.purge_counts is not None else None,
                            self.run_id,
                        ),
                    )
        for row in self.connection.execute(
            "SELECT market, COUNT(*) AS total FROM channel WHERE tracked = 1 GROUP BY market"
        ):
            if row["market"] in self.markets:
                self.markets[row["market"]]["tracked_channels"] = row["total"]
        self.units_today = db.daily_usage(self.connection, self.day)["units"]
        return exit_code

    def print_summary(self):
        for market, counts in self.markets.items():
            labels = {name.replace("_", " "): value for name, value in counts.items()}
            print(f"{market}: {purge.format_counts(labels)}")
        print(f"General units for {self.day} PT: {self.units_today}/{self.unit_budget}")
        if self.purge_counts is not None:
            print(f"Purge: {purge.format_counts(self.purge_counts)}")
        for error in self.errors:
            print(error, file=sys.stderr)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--no-search", action="store_true", help="skip search discovery")
    args = parser.parse_args()
    try:
        config = json.loads((db.REPO_ROOT / "config.json").read_text(encoding="utf-8"))
        with closing(db.connect()) as connection:
            collection = Collection(connection, config, lambda: datetime.now(UTC))
            exit_code = collection.run(no_search=args.no_search, root=db.REPO_ROOT)
            collection.print_summary()
            return exit_code
    except (KeyError, OSError, OverflowError, TypeError, ValueError, ZeroDivisionError, sqlite3.Error) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
