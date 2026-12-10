"""Read public own-channel results without modifying the collector database."""

from collections import Counter
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path
import sqlite3

from . import analyze, db


def results(path, config, now=None, *, local_tz=None):
    """Count local calendar weeks from retained uploads.

    None uses the OS local timezone for each timestamp, including historical DST.
    The four displayed weeks include the current incomplete week. The ramp can
    also use an older complete calendar week when retained uploads prove it had
    at least two long videos, even if its Monday is outside retention.
    """
    now = now if now is not None else datetime.now(UTC)
    local_now = now.astimezone(local_tz)
    result = {
        "status": "not_configured", "channel": None, "as_of": now.astimezone(UTC).isoformat(),
        "timezone": local_now.tzname(), "weeks": [],
        "ramp": {"rule": "3/week after 2/week held 3 consecutive complete weeks",
                 "consecutive_weeks_at_2plus": 0, "eligible": False},
        "videos": [],
    }
    if config.get("own_channel") is None:
        return result
    result["status"] = "not_found"
    path = Path(path)
    if not path.is_file():
        return result
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as connection:
        connection.row_factory = sqlite3.Row
        connection.execute("BEGIN")
        columns = {row[1] for row in connection.execute("PRAGMA table_info(channel)")}
        if "own" not in columns:
            return result
        channel = connection.execute("SELECT * FROM channel WHERE own = 1 ORDER BY id LIMIT 1").fetchone()
        if channel is None:
            return result
        result["status"] = "ok"
        result["channel"] = {"id": channel["id"], "title": channel["title"],
                             "subscribers": None if channel["hidden_subs"] else channel["subscriber_count"]}
        cutoff = now - db.RETENTION
        rows = connection.execute(
            """SELECT * FROM video WHERE channel_id = ? AND published_at >= ? AND published_at <= ?
               ORDER BY published_at DESC, id""",
            (channel["id"], db.timestamp(cutoff), db.timestamp(now)),
        ).fetchall()
        counts = Counter()
        for row in rows:
            published = datetime.fromisoformat(row["published_at"]).astimezone(local_tz)
            monday = published.date() - timedelta(days=published.weekday())
            counts[monday, row["is_short"]] += 1
            if row["is_short"] not in (0, 1) or len(result["videos"]) >= 30:
                continue
            item = {"views": None, "gain": dict.fromkeys(analyze.WINDOWS),
                    "span_hours": dict.fromkeys(analyze.WINDOWS)}
            video = analyze.Video(item, published.timestamp(), None, set(), set())
            snapshots = connection.execute(
                "SELECT video_id, ts, views FROM snapshot WHERE video_id = ? AND ts >= ? AND ts <= ? ORDER BY ts",
                (row["id"], db.timestamp(cutoff), db.timestamp(now)),
            ).fetchall()
            if snapshots:
                analyze.measure(video, snapshots, None)
            result["videos"].append({
                "id": row["id"], "title": row["title"], "published_at": row["published_at"],
                "format": "short" if row["is_short"] == 1 else "long", "views": item["views"],
                "gain": {window: item["gain"][window] for window in ("24h", "7d")},
            })
        current = local_now.date() - timedelta(days=local_now.weekday())
        for offset in range(3, -1, -1):
            monday = current - timedelta(weeks=offset)
            result["weeks"].append({"week_start": monday.isoformat(), "complete": offset != 0,
                                    "long_uploads": counts[monday, 0], "short_uploads": counts[monday, 1]})
        monday = current - timedelta(weeks=1)
        consecutive = 0
        while counts[monday, 0] >= 2:
            consecutive += 1
            monday -= timedelta(weeks=1)
        result["ramp"].update(consecutive_weeks_at_2plus=consecutive, eligible=consecutive >= 3)
    return result


def ramp_facts(result):
    lines = ["## Ramp facts", "", "Values are [Measured] and computed by the runner.", ""]
    if result["status"] != "ok":
        lines.append(result["status"])
    else:
        lines += ["| Week start | Complete | Long-form | Shorts |", "| --- | --- | --- | --- |"]
        for week in result["weeks"]:
            lines.append(f"| {week['week_start']} | {str(week['complete']).lower()} | "
                         f"{week['long_uploads']} | {week['short_uploads']} |")
        ramp = result["ramp"]
        lines += ["", f"consecutive_weeks_at_2plus: {ramp['consecutive_weeks_at_2plus']}",
                  f"eligible: {str(ramp['eligible']).lower()}"]
    return "\n".join(lines)
