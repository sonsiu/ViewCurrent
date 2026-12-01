"""Purge expired collector data, exports, and run evidence."""

from contextlib import closing
from datetime import UTC, datetime
import os
from pathlib import Path

if __package__:
    from . import db
else:
    import db


def purge_files(directory, cutoff, *, evidence_only=False):
    def raise_walk_error(error):
        raise error

    if directory.is_symlink() or directory.is_junction() or not directory.exists():
        return 0
    removed = 0
    for parent, directories, files in os.walk(directory, onerror=raise_walk_error):
        parent = Path(parent)
        directories[:] = [
            name for name in directories
            if not (parent / name).is_symlink() and not (parent / name).is_junction()
        ]
        for name in files:
            if evidence_only and name != "evidence.md":
                continue
            path = parent / name
            if path.is_symlink():
                continue
            try:
                if path.stat().st_mtime < cutoff:
                    path.unlink()
                    removed += 1
            except FileNotFoundError:
                continue
    return removed


def purge(connection, now, root=db.REPO_ROOT):
    cutoff = now - db.RETENTION
    cutoff_text = db.timestamp(cutoff)
    with db.write_batch(connection):
        snapshots = connection.execute(
            """DELETE FROM snapshot WHERE ts < ? OR video_id IN (
                   SELECT id FROM video WHERE published_at < ? OR fetched_at < ?
               )""",
            (cutoff_text, cutoff_text, cutoff_text),
        ).rowcount
        videos = connection.execute(
            "DELETE FROM video WHERE published_at < ? OR fetched_at < ?",
            (cutoff_text, cutoff_text),
        ).rowcount
        channels = connection.execute(
            "DELETE FROM channel WHERE fetched_at < ?", (cutoff_text,)
        ).rowcount
        # Quota keys are Pacific dates. Keep the boundary date to avoid
        # pruning any part of a day whose entries may still be within retention.
        for table in ("market_day", "channel_day"):
            connection.execute(f"DELETE FROM {table} WHERE quota_day < ?", (cutoff_text[:10],))

    exports = purge_files(root / "out", cutoff.timestamp())
    evidence = purge_files(root / "runs", cutoff.timestamp(), evidence_only=True)
    return dict(snapshots=snapshots, videos=videos, channels=channels, out=exports, evidence=evidence)


def format_counts(counts):
    return ", ".join(f"{count} {name}" for name, count in counts.items())


if __name__ == "__main__":
    with closing(db.connect()) as connection:
        print(f"Purge: {format_counts(purge(connection, datetime.now(UTC)))}")
