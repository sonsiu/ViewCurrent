"""Sample recent YouTube videos and score the M0 Shorts duration rule."""

import argparse
import csv
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import re
import sys
import tempfile
from urllib.error import HTTPError, URLError
from urllib.parse import quote, quote_plus, urlencode
from urllib.request import urlopen


REPO_ROOT = Path(__file__).resolve().parents[1]
SAMPLE_PATH = REPO_ROOT / "out" / "m0_shorts_sample.csv"
API_BASE = "https://www.googleapis.com/youtube/v3/"
SEARCH_QUERIES = ("explained", "how to", "facts", "vs", "top", "science")
FIELDS = ("video_id", "title", "channel", "duration_s", "rule_short", "shorts_url", "label")
DURATION = re.compile(
    r"P(?:(?P<days>[0-9]+)D)?"
    r"(?P<time>T(?:(?P<hours>[0-9]+)H)?(?:(?P<minutes>[0-9]+)M)?"
    r"(?:(?P<seconds>[0-9]+)S)?)?"
)


def duration_seconds(value):
    match = DURATION.fullmatch(value)
    if not match or value == "P" or match["time"] == "T":
        raise ValueError("Invalid YouTube duration")
    return sum(
        int(match[part] or 0) * factor
        for part, factor in (("days", 86400), ("hours", 3600), ("minutes", 60), ("seconds", 1))
    )


def rule_short(seconds):
    return "Y" if seconds <= 180 else "N"


def read_api_key():
    for line in (REPO_ROOT / ".env").read_text(encoding="utf-8-sig").splitlines():
        name, _, value = line.partition("=")
        if name.strip() != "YT_API_KEY":
            continue
        key = value.strip().strip("\"'")
        if key:
            return key
        break
    raise ValueError("YT_API_KEY is missing or empty in the repo root .env")


def api_get(resource, params, key):
    url = API_BASE + resource + "?" + urlencode({**params, "key": key})
    try:
        with urlopen(url, timeout=30) as response:
            return json.load(response)
    except HTTPError as exc:
        message = None
        try:
            with exc:
                message = json.load(exc)["error"]["message"]
        except (KeyError, OSError, TypeError, ValueError):
            pass
        if isinstance(message, str):
            message = re.sub(r"([?&]key=)[^&\s]+", r"\1[redacted]", message, flags=re.I)
            for secret in (key, quote(key, safe=""), quote_plus(key)):
                message = message.replace(secret, "[redacted]")
        raise RuntimeError(f"{resource} HTTP {exc.code}: {message or 'API request failed'}") from None
    except (OSError, URLError, ValueError):
        raise RuntimeError(f"{resource} request failed or returned invalid JSON") from None


def select_sample(videos):
    quotas = (35, 35, 30)
    bands = ([], [], [])
    for video in sorted(videos, key=lambda row: (row["duration_s"], row["video_id"])):
        seconds = video["duration_s"]
        if 0 < seconds <= 60:
            bands[0].append(video)
        elif 60 < seconds <= 180:
            bands[1].append(video)
        elif 180 < seconds <= 240:
            bands[2].append(video)

    available = sum(map(len, bands))
    if available < sum(quotas):
        raise RuntimeError(f"Collected {available} eligible videos, fewer than the 100 needed")

    selected = []
    for band, quota in zip(bands, quotas):
        selected.extend(band[:quota])
    surplus = [band[quota:] for band, quota in zip(bands, quotas)]
    for index, (band, quota) in enumerate(zip(bands, quotas)):
        needed = max(0, quota - len(band))
        for neighbor in sorted(range(len(bands)), key=lambda other: abs(other - index)):
            take = min(needed, len(surplus[neighbor]))
            selected.extend(surplus[neighbor][:take])
            del surplus[neighbor][:take]
            needed -= take
            if not needed:
                break
    return sorted(selected, key=lambda row: (row["duration_s"], row["video_id"]))


def write_sample(rows, path):
    path.parent.mkdir(parents=True, exist_ok=True)
    temp_path = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", newline="", dir=path.parent, delete=False
        ) as output:
            temp_path = Path(output.name)
            writer = csv.DictWriter(output, fieldnames=FIELDS)
            writer.writeheader()
            writer.writerows(rows)
        temp_path.replace(path)
    finally:
        if temp_path is not None:
            temp_path.unlink(missing_ok=True)


def sample():
    key = read_api_key()
    published_after = (datetime.now(timezone.utc) - timedelta(days=7)).strftime(
        "%Y-%m-%dT%H:%M:%SZ"
    )
    search_calls = other_units = 0
    try:
        ids = set()
        for index, query in enumerate(SEARCH_QUERIES):
            params = {
                "part": "id",
                "type": "video",
                "regionCode": "US",
                "relevanceLanguage": "en",
                "publishedAfter": published_after,
                "maxResults": 50,
                "q": query,
            }
            if index < len(SEARCH_QUERIES) - 1:
                params["videoDuration"] = "short"
            search_calls += 1
            response = api_get("search", params, key)
            ids.update(item["id"]["videoId"] for item in response.get("items", []))

        ids = sorted(ids)
        videos = {}
        for start in range(0, len(ids), 50):
            other_units += 1
            response = api_get(
                "videos", {"part": "contentDetails,snippet", "id": ",".join(ids[start:start + 50])}, key
            )
            for item in response.get("items", []):
                snippet = item["snippet"]
                if snippet.get("liveBroadcastContent") in ("live", "upcoming"):
                    continue
                seconds = duration_seconds(item["contentDetails"]["duration"])
                if seconds == 0:
                    continue
                video_id = item["id"]
                videos[video_id] = {
                    "video_id": video_id,
                    "title": snippet["title"],
                    "channel": snippet["channelTitle"],
                    "duration_s": seconds,
                    "rule_short": rule_short(seconds),
                    "shorts_url": f"https://www.youtube.com/shorts/{video_id}",
                    "label": "",
                }

        write_sample(select_sample(videos.values()), SAMPLE_PATH)
    finally:
        print(f"Search calls: {search_calls}/100 daily. Other units: {other_units}.")
    print(f"CSV: {SAMPLE_PATH}")
    return 0


def score_rows(rows):
    counts = dict.fromkeys(("TP", "FP", "FN", "TN"), 0)
    blank = 0
    mistakes = []
    for row in rows:
        label = (row["label"] or "").strip().upper()
        if not label:
            blank += 1
            continue
        if label not in ("Y", "N"):
            raise ValueError(f"Invalid label for {row['video_id']}. Use Y or N.")
        seconds = int(row["duration_s"])
        prediction = rule_short(seconds)
        correct = prediction == label
        counts[("T" if correct else "F") + ("P" if prediction == "Y" else "N")] += 1
        if not correct:
            mistakes.append((row["video_id"], seconds))
    return counts, blank, mistakes


def score(path):
    with path.open(encoding="utf-8-sig", newline="") as input_file:
        rows = csv.DictReader(input_file)
        if not {"video_id", "duration_s", "label"}.issubset(rows.fieldnames or []):
            raise ValueError("CSV must include video_id, duration_s, and label columns")
        counts, blank, mistakes = score_rows(rows)

    labelled = sum(counts.values())
    correct = counts["TP"] + counts["TN"]
    print(f"Labelled: {labelled}. Blank labels skipped: {blank}.")
    print(f"Accuracy: {correct / labelled:.2%}" if labelled else "Accuracy: n/a")
    print("Confusion matrix (rule as prediction): " + ", ".join(
        f"{name}={count}" for name, count in counts.items()
    ))
    print("Misclassified video IDs and durations:")
    for video_id, seconds in mistakes:
        print(f"  {video_id} ({seconds} s)")
    if not mistakes:
        print("  None")
    return 0 if labelled >= 90 and 100 * correct >= 95 * labelled else 1


def selftest():
    assert [duration_seconds(value) for value in ("PT1M5S", "PT59S", "PT1H2M", "P0D")] == [
        65, 59, 3720, 0
    ]
    rows = csv.DictReader([
        "video_id,duration_s,label", "tp,180,y", "fp,60,n", "fn,181,Y", "tn,240,N", "blank,59, "
    ])
    counts, blank, mistakes = score_rows(rows)
    assert counts == {"TP": 1, "FP": 1, "FN": 1, "TN": 1}
    assert blank == 1
    assert mistakes == [("fp", 60), ("fn", 181)]
    print("Selftest passed.")
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_subparsers(dest="mode")
    modes.add_parser("sample", help="collect a CSV for manual labelling (default)")
    score_parser = modes.add_parser("score", help="score a manually labelled CSV")
    score_parser.add_argument("--csv", type=Path, default=SAMPLE_PATH)
    modes.add_parser("selftest", help="run offline assertions")
    args = parser.parse_args()

    try:
        if args.mode == "score":
            return score(args.csv)
        if args.mode == "selftest":
            return selftest()
        return sample()
    except (OSError, RuntimeError, TypeError, ValueError, csv.Error) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
