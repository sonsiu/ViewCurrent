"""Build offline exports from a consistent, read-only collector snapshot.

Within each market/kind, tokenize titles and individual tags, using stopwords
and punctuation as phrase boundaries. Count distinct videos sharing each
(topic, phrase) pair. Each video joins its most frequent pair shared by at
least two videos, preferring longer phrases and then lexical order on ties.
Only seed groups with members from at least three channels become niches.
Videos without topic metadata can cluster together on phrases alone. A niche
label uses its seed phrase and the most common other phrase among its members,
preferring another shared phrase when present. Keywords are recurring phrases
regardless of topic. Short breakout buckets omit the duration dimension;
unassigned videos have no niche bucket.
"""

from bisect import bisect_left
from collections import Counter, defaultdict
from contextlib import closing
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from heapq import nsmallest
import hashlib
from itertools import groupby, pairwise
import json
import os
from pathlib import Path
import re
import sqlite3
from statistics import median
from tempfile import NamedTemporaryFile
from unicodedata import normalize
from urllib.parse import unquote, urlsplit

if __package__:
    from . import db, scope
else:
    import db
    import scope


HOUR = 3600
DAY = 24 * HOUR
WINDOWS = {"24h": (24, 6), "7d": (168, 12), "30d": (720, 24)}
CHANGES = [
    {"date": "2025-03-31", "note": "Shorts count every start/replay"},
    {"date": "2026-08-27", "note": "All formats count from first frame"},
    {"date": "2026-11-16", "note": "Co-views included"},
]
DEFINITIONS = {
    "views_gained": "Latest views minus views at the closest snapshot within the window tolerance. For newer videos, all views since publication count. Actual spans are reported. Popular lists rank by 7-day gains, and growth compares consecutive weeks on the same videos.",
    "breakout": "Top 10% by 7-day gain in a niche, duration, age and subscriber bucket with at least 10 measured videos. New entrants have no video in the niche more than 7 days earlier.",
    "shape": "Broad means at least 4 breakout channels and a top video below 50% of 7-day gain. Spike means the top video accounts for at least 70%. Other measured groups are Mixed.",
    "durability": "Median views gained between days 8 and 30 after publication.",
    "coverage": "In-scope channels, videos and share snapshotted in the 24 hours before the latest finished run. Low below 20 channels, 100 videos or 80% recent snapshots.",
    "labels": {
        "Measured": "Numbers derived from collected YouTube data.",
        "Candidate": "Phrases from titles and tags.",
        "Not measured": "Judgment or information outside the collected data.",
    },
}
STOPWORDS = {
    "en": frozenset("a an and are as at be by for from has have how i in is it its of on or that the their this to was we were what when where which who will with you your".split()),
    "vi": frozenset("bạn các cái cho có của đã đang đây để được là mà một này những ở rất sẽ tôi trong từ và với về".split()),
}
TOKENS = re.compile(r"[^\W_]+|[^\w\s]|_", re.UNICODE)
FORMATS = {
    "<8m": ("duration", "<8 min"),
    "8-20m": ("duration", "8–20 min"),
    ">20m": ("duration", ">20 min"),
    "vs": ("title_pattern", "Versus"),
    "how_to": ("title_pattern", "How to"),
    "top_n": ("title_pattern", "Top N"),
    "explained": ("title_pattern", "Explained"),
    "live": ("live", "Live"),
    "premiere": ("live", "Premiere"),
}
TITLE_PATTERNS = {
    "vs": re.compile(r"\b(?:vs|versus|đối đầu)\b", re.IGNORECASE),
    "how_to": re.compile(r"\b(?:how\s+to|cách\s+(?:làm|để))\b", re.IGNORECASE),
    "top_n": re.compile(r"\btop\s*\d+\b", re.IGNORECASE),
    "explained": re.compile(r"\b(?:explained|giải thích)\b", re.IGNORECASE),
}
SECTIONS = ("niches", "formats", "topics", "keywords")


def epoch(value):
    return datetime.fromisoformat(value).timestamp()


def utc_text(value):
    return value.astimezone(UTC).isoformat().replace("+00:00", "Z")


def array(text):
    return (json.loads(text) or []) if text else []


def phrases_for(title, tags, language):
    stopwords = STOPWORDS.get(language, STOPWORDS["en"])
    max_length = 4 if language == "vi" else 3
    phrases = set()
    for source in (title, *tags):
        recent = []
        for token in TOKENS.findall(normalize("NFC", source).casefold()):
            if not token.isalnum() or token in stopwords:
                recent.clear()
                continue
            recent.append(token)
            if len(recent) > max_length:
                del recent[0]
            for length in range(2, len(recent) + 1):
                phrases.add(" ".join(recent[-length:]))
    return phrases


def topics_for(urls):
    topics = set()
    for url in urls:
        segment = urlsplit(url).path.rstrip("/").rsplit("/", 1)[-1]
        if segment:
            topics.add(unquote(segment).replace("_", " "))
    return topics


def format_ids(title, duration, short, live):
    formats = []
    if not short and duration is not None:
        formats.append("<8m" if duration < 480 else "8-20m" if duration <= 1200 else ">20m")
    formats.extend(name for name, pattern in TITLE_PATTERNS.items() if pattern.search(title))
    if live == "live":
        formats.append("live")
    elif live in ("upcoming", "premiere"):
        formats.append("premiere")
    return formats


def subscriber_band(subscribers, hidden):
    if hidden or subscribers is None:
        return None
    if subscribers < 10_000:
        return "<10k"
    if subscribers < 100_000:
        return "10k-100k"
    if subscribers <= 1_000_000:
        return "100k-1M"
    return ">1M"


def age_band(age):
    if age < 2 * DAY:
        return "0-2d"
    if age < 7 * DAY:
        return "2-7d"
    return "7-30d"


@dataclass
class Video:
    item: dict
    published: float
    duration_format: str | None
    phrases: set
    topics: set
    latest: float | None = None
    recent: bool = False
    weeks: tuple | None = None
    durability: int | None = None
    daily: list = field(default_factory=list)


def nearest(times, target, tolerance):
    right = bisect_left(times, target)
    # The older snapshot wins an exact tie.
    candidates = range(max(0, right - 1), min(len(times), right + 1))
    index = min(candidates, key=lambda index: abs(times[index] - target))
    return index if abs(times[index] - target) <= tolerance else None


def measure(video, rows, last_finished):
    times = [epoch(row[1]) for row in rows]
    values = [row[2] for row in rows]
    video.latest = latest = times[-1]
    if last_finished is not None:
        index = bisect_left(times, last_finished - DAY)
        video.recent = index < len(times) and times[index] <= last_finished
    current = values[-1]
    item = video.item
    item.update(views=current, views_at=rows[-1][1], age_band=age_band(latest - video.published))

    if current is not None:
        for window, (hours, tolerance) in WINDOWS.items():
            target = latest - hours * HOUR
            if video.published > target:
                gain, span = current, latest - video.published
            else:
                index = nearest(times, target, tolerance * HOUR)
                if index is None or values[index] is None:
                    continue
                gain, span = current - values[index], latest - times[index]
            item["gain"][window] = gain
            item["span_hours"][window] = span / HOUR

        week = nearest(times, latest - 7 * DAY, 12 * HOUR)
        fortnight = nearest(times, latest - 14 * DAY, 12 * HOUR)
        if (week is not None and fortnight is not None
                and values[week] is not None and values[fortnight] is not None):
            video.weeks = (current - values[week], values[week] - values[fortnight])

    day8 = nearest(times, video.published + 8 * DAY, DAY)
    day30 = nearest(times, video.published + 30 * DAY, DAY)
    if day8 is not None and day30 is not None:
        if values[day8] is not None and values[day30] is not None:
            video.durability = values[day30] - values[day8]

    # Timestamps are UTC. Integer epoch days also handle gaps without filling them.
    by_day = {int(ts // DAY): views for ts, views in zip(times, values)}
    for day, views in by_day.items():
        previous = by_day.get(day - 1)
        if views is not None and previous is not None:
            video.daily.append((day, views - previous))


def load_videos(connection, languages, last_finished, excluded_countries=None):
    videos = {}
    channels = {}
    columns = {row[1] for row in connection.execute("PRAGMA table_info(channel)")}
    predicate, params = scope.video_scope(
        excluded_countries or {}, country="c.country" if "country" in columns else "NULL",
    )
    if "own" in columns:
        predicate += " AND COALESCE(c.own, 0) = 0"
    for row in connection.execute(f"""
        SELECT v.*, c.title AS channel_title, c.subscriber_count, c.hidden_subs
        FROM video v LEFT JOIN channel c ON c.id = v.channel_id
        WHERE {predicate}
        ORDER BY v.id
    """, params):
        market = row["market"]
        if market not in languages:
            continue
        channel = row["channel_id"]
        subscribers = None if row["hidden_subs"] else row["subscriber_count"]
        band = subscriber_band(subscribers, row["hidden_subs"])
        channels[market, channel] = {
            "id": channel, "title": row["channel_title"], "subscribers": subscribers,
            "sub_band": band, "videos": 0, "breakouts": 0,
        }
        title = row["title"] or ""
        duration = row["duration_s"]
        short = row["is_short"] == 1
        formats = format_ids(title, duration, short, row["live_content"])
        item = {
            "id": row["id"], "channel_id": channel, "title": row["title"],
            "published_at": row["published_at"], "duration_s": duration,
            "inferred_short": short, "lang_unverified": row["lang_match"] is None,
            "niche_id": None, "formats": formats, "views": None, "views_at": None,
            "gain": dict.fromkeys(WINDOWS), "span_hours": dict.fromkeys(WINDOWS),
            "age_band": None, "sub_band": band, "breakout": False, "new_entrant": False,
        }
        videos[item["id"]] = (market, Video(
            item, epoch(row["published_at"]), formats[0] if not short and duration is not None else None,
            phrases_for(title, array(row["tags_json"]), languages[market]),
            topics_for(array(row["topic_categories_json"])),
        ))

    snapshots = connection.execute(f"""
        SELECT s.video_id, s.ts, s.views FROM snapshot s
        JOIN video v ON v.id = s.video_id
        LEFT JOIN channel c ON c.id = v.channel_id
        WHERE {predicate}
        ORDER BY s.video_id, s.ts
    """, params)
    for video_id, rows in groupby(snapshots, key=lambda row: row[0]):
        if video_id in videos:
            measure(videos[video_id][1], list(rows), last_finished)
    return videos.values(), channels


def niche_groups(videos):
    counts = Counter(
        (topic, phrase)
        for video in videos
        for topic in (video.topics or ("",))
        for phrase in video.phrases
    )
    groups = defaultdict(list)
    for video in videos:
        candidates = (
            (topic, phrase)
            for topic in (video.topics or ("",))
            for phrase in video.phrases
            if counts[topic, phrase] >= 2
        )
        seed = min(candidates, key=lambda pair: (-counts[pair], -pair[1].count(" "), pair), default=None)
        if seed is not None:
            groups[seed].append(video)
    return groups


def mark_breakouts(videos):
    buckets = defaultdict(list)
    oldest = {}
    for video in videos:
        item = video.item
        channel = item["channel_id"]
        oldest[channel] = min(oldest.get(channel, video.published), video.published)
        if item["gain"]["7d"] is not None:
            bucket = video.duration_format, item["age_band"], item["sub_band"]
            buckets[bucket].append(video)
    for members in buckets.values():
        if len(members) >= 10:
            for video in nsmallest((len(members) + 9) // 10, members, key=lambda video: video_rank(video, "7d")):
                video.item["breakout"] = True
                video.item["new_entrant"] = video.published - oldest[video.item["channel_id"]] <= 7 * DAY


def video_rank(video, window):
    gain = video.item["gain"][window]
    return (-gain if gain is not None else 0, video.item["id"])


def metrics(videos):
    gains = {}
    for window in WINDOWS:
        measured = [video.item["gain"][window] for video in videos if video.item["gain"][window] is not None]
        gains[window] = sum(measured) if measured else None
    ranking_window = "7d" if gains["7d"] is not None else "24h"
    ranked = nsmallest(10, (video for video in videos if video.item["gain"][ranking_window] is not None),
                       key=lambda video: video_rank(video, ranking_window))

    this_week = previous_week = 0
    for video in videos:
        if video.weeks is not None:
            this_week += video.weeks[0]
            previous_week += video.weeks[1]
    durable = [video.durability for video in videos if video.durability is not None]
    breakouts = [video for video in videos if video.item["breakout"]]
    breakout_channels = len({video.item["channel_id"] for video in breakouts})
    share = shape = None
    if gains["7d"]:
        share = ranked[0].item["gain"]["7d"] / gains["7d"]
        if share < 0.5 and breakout_channels >= 4:
            shape = "Broad"
        elif share >= 0.7:
            shape = "Spike"
        else:
            shape = "Mixed"
    return {
        "videos": len(videos), "channels": len({video.item["channel_id"] for video in videos}),
        "gain": gains, "growth_wow": (this_week - previous_week) / previous_week if previous_week else None,
        "breakouts": len(breakouts), "breakout_channels": breakout_channels,
        "new_entrant_breakouts": sum(video.item["new_entrant"] for video in breakouts),
        "top_video_share": share, "shape": shape, "durability": median(durable) if durable else None,
        "top_video_ids": [video.item["id"] for video in ranked],
    }


def niche_metrics(members, niche_id, seed):
    topic, phrase = seed
    phrases = Counter(word for video in members for word in video.phrases if word != phrase)
    other = min(phrases, key=lambda word: (-phrases[word], -word.count(" "), word), default=None)
    label_phrases = [phrase, other] if other else [phrase]
    topics = Counter(word for video in members for word in video.topics)
    ordered_topics = sorted(topics, key=lambda word: (-topics[word], word))
    daily_gains = Counter()
    daily_counts = Counter()
    for video in members:
        video.item["niche_id"] = niche_id
        for day, gain in video.daily:
            daily_gains[day] += gain
            daily_counts[day] += 1
    mark_breakouts(members)
    return {
        "id": niche_id,
        "label": (topic or "Uncategorized") + " · " + " / ".join(label_phrases),
        "phrases": label_phrases, "topics": ordered_topics,
        "daily": [
            {"date": datetime.fromtimestamp(day * DAY, UTC).date().isoformat(),
             "gain": daily_gains[day], "videos": daily_counts[day]}
            for day in sorted(daily_counts)
        ],
        **metrics(members),
    }


def rank_groups(item):
    gains = item["gain"]
    gain = gains["7d"] if gains["7d"] is not None else gains["24h"]
    identity = item.get("id") or item.get("topic") or item["phrase"]
    return (gain is None, -gain if gain is not None else 0, identity)


def analyze_kind(market, kind, videos):
    niches = niche_groups(videos)
    formats, topics, keywords = defaultdict(list), defaultdict(list), defaultdict(list)
    for video in videos:
        for name in video.item["formats"]:
            formats[name].append(video)
        for topic in video.topics:
            topics[topic].append(video)
        for phrase in video.phrases:
            keywords[phrase].append(video)
    groups = {
        "niches": [
            niche_metrics(members, f"{market}-{kind}-" +
                          hashlib.sha1("\x1f".join(seed).encode("utf-8")).hexdigest()[:8], seed)
            for seed, members in sorted(niches.items())
            if len({video.item["channel_id"] for video in members}) >= 3
        ],
        "formats": [
            {"id": name, "type": FORMATS[name][0], "label": FORMATS[name][1], **metrics(members)}
            for name, members in formats.items()
        ],
        "topics": [{"topic": topic, **metrics(members)} for topic, members in topics.items()],
        "keywords": [
            {"phrase": phrase, "label": "Candidate", **metrics(members)}
            for phrase, members in keywords.items() if len(members) >= 2
        ],
    }
    for entries in groups.values():
        entries.sort(key=rank_groups)
    for section in ("niches", "keywords"):
        del groups[section][100:]
    return groups


def run_health(connection, config, now):
    rows = connection.execute("SELECT * FROM collection_run ORDER BY started_at DESC, id DESC")
    cutoff = (now - db.RETENTION).timestamp()
    runs = []
    last_finished = last_success = None
    quota = {}
    for row in rows:
        if row["finished_at"] is not None:
            if last_finished is None:
                last_finished = epoch(row["finished_at"])
            if last_success is None and row["errors"] is None:
                last_success = row["finished_at"]
        if epoch(row["started_at"]) < cutoff:
            continue
        run = {key: row[key] for key in (
            "id", "started_at", "finished_at", "quota_day", "units", "search_calls", "gaps_note", "errors"
        )}
        run["search_exhausted"] = "search_exhausted" in row.keys() and bool(row["search_exhausted"])
        purge = row["purge_json"] if "purge_json" in row.keys() else None
        run["purge"] = json.loads(purge) if purge is not None else None
        runs.append(run)
        day = row["quota_day"]
        if day not in quota:
            quota[day] = {
                "quota_day": day, "units": 0, "unit_budget": config["daily_unit_budget"],
                "search_calls": 0, "search_budget": config["daily_search_calls"],
            }
        quota[day]["units"] += row["units"]
        quota[day]["search_calls"] += row["search_calls"]

    gaps = []
    for earlier, later in pairwise(reversed(runs)):
        start, end = earlier["started_at"], later["started_at"]
        hours = (epoch(end) - epoch(start)) / HOUR
        if hours > 6:
            gaps.append({"from": start, "to": end, "hours": hours})
    return {
        "last_successful_run_at": last_success, "runs": runs,
        "quota_days": [quota[day] for day in sorted(quota, reverse=True)], "gaps": gaps,
    }, last_finished


def market_windows(videos):
    latest = max((video.latest for video in videos if video.latest is not None), default=None)
    changes = [(epoch(change["date"] + "T00:00:00Z"), change["date"]) for change in CHANGES]
    windows = {}
    for window, (hours, tolerance) in WINDOWS.items():
        spans = [video.item["span_hours"][window] for video in videos if video.item["span_hours"][window] is not None]
        crossed = next((date for ts, date in reversed(changes)
                        if latest is not None and latest - hours * HOUR <= ts <= latest), None)
        windows[window] = {
            "target_hours": hours, "tolerance_hours": tolerance, "available": bool(spans),
            "span_hours": {"min": min(spans, default=None), "median": median(spans) if spans else None,
                           "max": max(spans, default=None)},
            "videos_measured": len(spans), "videos_insufficient": len(videos) - len(spans),
            "crosses_change": crossed,
        }
    return windows


def analyze_market(market, language, videos, channels):
    kinds = {}
    referenced = set()
    for kind in ("short", "long"):
        members = [video for video in videos if video.item["inferred_short"] == (kind == "short")]
        kinds[kind] = analyze_kind(market, kind, members)
        referenced.update(video_id for entries in kinds[kind].values()
                          for entry in entries for video_id in entry["top_video_ids"])

    niche_ids = {entry["id"] for groups in kinds.values() for entry in groups["niches"]}
    exported = [video.item for video in videos if video.item["id"] in referenced]
    for item in exported:
        if item["niche_id"] not in niche_ids:
            item["niche_id"] = None
    channel_ids = {item["channel_id"] for item in exported}
    all_channels = {video.item["channel_id"] for video in videos}
    for video in videos:
        item = video.item
        channel = channels[market, item["channel_id"]]
        channel["videos"] += 1
        channel["breakouts"] += item["breakout"]

    good_pct = sum(video.recent for video in videos) / len(videos) if videos else 0
    reasons = [
        reason for low, reason in (
            (len(all_channels) < 20, "channels < 20"),
            (len(videos) < 100, "videos < 100"),
            (good_pct < 0.8, "good snapshots < 80%"),
        ) if low
    ]
    return {
        "id": market, "language": language,
        "coverage": {
            "channels": len(all_channels), "videos": len(videos), "good_snapshot_pct": good_pct,
            "low": bool(reasons), "reasons": reasons,
        },
        "windows": market_windows(videos), "kinds": kinds, "videos": exported,
        "channels": [channels[market, channel] for channel in sorted(channel_ids)],
    }


def build_export(path, config, now=None):
    now = now if now is not None else datetime.now(UTC)
    languages = {market["id"]: market["relevanceLanguage"] for market in config["markets"]}
    excluded_countries = scope.excluded_countries(config)
    with closing(sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True)) as connection:
        connection.row_factory = sqlite3.Row
        connection.execute("BEGIN")
        health, last_finished = run_health(connection, config, now)
        videos, channels = load_videos(connection, languages, last_finished, excluded_countries)

    by_market = defaultdict(list)
    for market, video in videos:
        by_market[market].append(video)
    return {
        "schema_version": 3, "generated_at": utc_text(now),
        "filters": {
            "lang_match": [1, None], "exclude_channel_countries": excluded_countries,
            "exclude_indic_titles_when_country_unknown": True,
        },
        "definitions": DEFINITIONS, "view_count_changes": CHANGES, "health": health,
        "markets": [
            analyze_market(market, language, by_market[market], channels)
            for market, language in languages.items()
        ],
    }


def display(value):
    if value is None:
        return "insufficient data"
    return f"{value:,}" if isinstance(value, int) else str(value)


def inline(value, limit=64):
    if value is None:
        return "insufficient data"
    clean = " ".join(value.split())
    if len(clean) > limit:
        clean = clean[:limit - 1] + "…"
    return re.sub(r"([\\`*_\[\]<>])", lambda match: "\\" + match[0], clean)


def markdown(export):
    definitions = export["definitions"]
    health = export["health"]
    quota = health["quota_days"]
    recent_quota = (
        f"{quota[0]['units']:,}/{quota[0]['unit_budget']:,} units and "
        f"{quota[0]['search_calls']}/{quota[0]['search_budget']} searches on {quota[0]['quota_day']}"
        if quota else "quota insufficient data"
    )
    purge_counts = next((run["purge"] for run in health["runs"] if run["purge"] is not None), None)
    purge_summary = (
        ", ".join(f"{count:,} {name}" for name, count in purge_counts.items())
        if purge_counts is not None else "insufficient data"
    )
    blocks = [
        ("# ViewCurrent\n", [
            f"Data health — Last successful run {display(health['last_successful_run_at'])}. "
            f"{len(health['runs'])} runs, {len(health['gaps'])} gaps over 6h. "
            f"{recent_quota}. Latest purge ({purge_summary}).",
        ]),
        ("## Definitions", [
            f"- **{key.replace('_', ' ').capitalize()}** — {value}"
            for key, value in definitions.items() if key != "labels"
        ] + [f"- **{label}** — {meaning}" for label, meaning in definitions["labels"].items()]),
    ]
    fixed_blocks = {0, 1}
    for market in export["markets"]:
        coverage = market["coverage"]
        snapshots = f"{coverage['good_snapshot_pct']:.0%}"
        coverage_line = f"{coverage['channels']:,} channels, {coverage['videos']:,} videos, {snapshots} recent snapshots."
        if coverage["low"]:
            coverage_line += " Low coverage (" + ", ".join(coverage["reasons"]) + ")."
        spans = []
        for window, info in market["windows"].items():
            span = info["span_hours"]
            detail = "insufficient data"
            if info["available"]:
                detail = f"{span['min']:.1f}–{span['max']:.1f}h (median {span['median']:.1f}h)"
            if info["crosses_change"] is not None:
                detail += f", view-count change {info['crosses_change']}"
            spans.append(window + " " + detail)
        fixed_blocks.add(len(blocks))
        blocks.append((f"## {inline(market['id'])}", [coverage_line, "Actual spans — " + " · ".join(spans)]))
        by_id = {video["id"]: video for video in market["videos"]}
        for kind, groups in market["kinds"].items():
            fixed_blocks.add(len(blocks))
            blocks.append((f"### {'Shorts' if kind == 'short' else 'Long-form'}", []))
            niche_lines = []
            for niche in groups["niches"][:10]:
                gains = " · ".join(f"{window} {display(niche['gain'][window])}" for window in WINDOWS)
                support = " · ".join(
                    f"`{video_id}` {inline(by_id[video_id]['title'], 48)}" for video_id in niche["top_video_ids"][:3]
                )
                line = f"- {inline(niche['label'])} — {gains} · {display(niche['shape'])}"
                niche_lines.append(line + (f" · {support}" if support else ""))
            blocks.append(("**Niches**", niche_lines or ["- insufficient data"]))
            for window in WINDOWS:
                for section in ("formats", "topics", "keywords"):
                    best = nsmallest(5, groups[section], key=lambda item: (
                        item["gain"][window] is None, -(item["gain"][window] or 0), rank_groups(item)[2],
                    ))
                    entries = []
                    for item in best:
                        name = item["phrase"] if section == "keywords" else item.get("label", item.get("topic"))
                        entries.append(f"- {inline(name)} — {display(item['gain'][window])} · {display(item['shape'])}")
                    label = "Keywords (Candidate)" if section == "keywords" else section.capitalize()
                    blocks.append((f"**{window} {label}**", entries or ["- insufficient data"]))

    note = "\nLists truncated to fit 15,000 characters.\n"

    def render():
        return "\n\n".join("\n".join((heading, *lines)) for heading, lines in blocks) + "\n"

    report = render()
    if len(report) > 15_000:
        # Remove the lowest-ranked rows across sections while keeping all headings.
        while len(report) + len(note) > 15_000:
            index = max((i for i in range(len(blocks)) if i not in fixed_blocks),
                        key=lambda i: len(blocks[i][1]))
            if not blocks[index][1]:
                return report[:15_000 - len(note)] + note
            blocks[index][1].pop()
            report = render()
        report += note
    return report


def atomic_write(path, contents):
    temporary = None
    try:
        with NamedTemporaryFile(dir=path.parent, mode="w", encoding="utf-8", newline="\n", delete=False) as handle:
            temporary = Path(handle.name)
            handle.write(contents)
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def main():
    config = json.loads((db.REPO_ROOT / "config.json").read_text(encoding="utf-8"))
    export = build_export(db.DB_PATH, config)
    output = db.REPO_ROOT / "out"
    output.mkdir(exist_ok=True)
    atomic_write(output / "export.json", json.dumps(export, ensure_ascii=False, separators=(",", ":")) + "\n")
    atomic_write(output / "export.md", markdown(export))


if __name__ == "__main__":
    main()
