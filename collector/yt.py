"""Standard-library helpers for the YouTube Data API."""

from http.client import IncompleteRead
import json
from pathlib import Path
import re
from time import sleep
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import urlopen


REPO_ROOT = Path(__file__).resolve().parents[1]
API_BASE = "https://www.googleapis.com/youtube/v3/"
QUOTA_REASONS = {"quotaExceeded", "dailyLimitExceeded", "rateLimitExceeded"}
DURATION = re.compile(
    r"P(?:(?P<days>[0-9]+)D)?"
    r"(?P<time>T(?:(?P<hours>[0-9]+)H)?(?:(?P<minutes>[0-9]+)M)?"
    r"(?:(?P<seconds>[0-9]+(?:[.,][0-9]+)?)S)?)?"
)


class APIError(RuntimeError):
    """A YouTube request failed."""

    def __init__(self, message, status=None):
        super().__init__(message)
        self.status = status


class QuotaExceeded(APIError):
    """YouTube rejected a request because its quota was exhausted."""


def read_api_key():
    for line in (REPO_ROOT / ".env").read_text(encoding="utf-8-sig").splitlines():
        name, _, value = line.partition("=")
        if name.strip() == "YT_API_KEY":
            key = value.strip().strip("\"'")
            if key:
                return key
            break
    raise ValueError("YT_API_KEY is missing or empty in the repo root .env")


def api_get(resource, params, *, before_retry=None):
    """Retry transient failures unless before_retry returns False or raises."""
    try:
        key = read_api_key()
    except (OSError, UnicodeError, ValueError):
        raise ValueError("Could not read YT_API_KEY from the repo root .env") from None

    url = API_BASE + resource + "?" + urlencode({**params, "key": key})
    for attempts, delay in enumerate((2, 8, None), start=1):
        status = None
        try:
            with urlopen(url, timeout=30) as response:
                result = json.load(response)
            if not isinstance(result, dict):
                raise ValueError("Expected a JSON object")
            return result
        except HTTPError as exc:
            status = exc.code
            detail = f"{type(exc).__name__} (HTTP {status})"
            if _is_quota_error(exc):
                raise QuotaExceeded(f"{resource} quota exceeded: {detail}", status=status) from None
            if status not in (500, 502, 503, 504):
                raise APIError(f"{resource} request failed: {detail}", status=status) from None
        except (OSError, IncompleteRead, ValueError) as exc:
            detail = type(exc).__name__
            if isinstance(exc, URLError) and isinstance(exc.reason, BaseException):
                detail += f" ({type(exc.reason).__name__})"

        if delay is None:
            break
        sleep(delay)
        if before_retry is not None and before_retry() is False:
            break
    attempt_label = "attempt" if attempts == 1 else "attempts"
    raise APIError(f"{resource} request failed after {attempts} {attempt_label}: {detail}", status=status) from None


def _is_quota_error(exc):
    try:
        with exc:
            error = json.load(exc).get("error", {})
    except (AttributeError, OSError, IncompleteRead, ValueError):
        error = {}
    if exc.code == 429:
        return True
    if not isinstance(error, dict):
        return False
    details = error.get("errors")
    message = error.get("message")
    return (
        isinstance(details, list) and any(
            isinstance(item, dict) and isinstance(item.get("reason"), str)
            and item["reason"] in QUOTA_REASONS for item in details
        ) or isinstance(message, str) and "quota exceeded" in message.lower()
    )


def duration_seconds(value):
    """Parse the ISO 8601 day/time durations returned by YouTube."""
    match = DURATION.fullmatch(value)
    if not match or value == "P" or match["time"] == "T":
        raise ValueError("Invalid YouTube duration")
    whole_seconds = (
        int(match["days"] or 0) * 86400
        + int(match["hours"] or 0) * 3600
        + int(match["minutes"] or 0) * 60
    )
    seconds = (match["seconds"] or "0").replace(",", ".")
    return whole_seconds + (float(seconds) if "." in seconds else int(seconds))


def is_short(duration_s, embed_w, embed_h):
    return (
        duration_s <= 180
        and embed_w is not None
        and embed_h is not None
        and embed_h >= embed_w
    )
