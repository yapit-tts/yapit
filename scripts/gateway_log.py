#!/usr/bin/env -S uv run --script --quiet
# /// script
# requires-python = ">=3.11"
# dependencies = ["tyro"]
# ///
"""The synced gateway logs (data/logs/gateway*.jsonl), one line per record.

Reads every gateway log file in the directory, rotated ones included, oldest
first. Times are UTC.

`lines` prints each record as: time, level, module, message (newlines folded,
cut to 200 characters), then request_id, user_id and the exception type where
the record has them, tab-separated.

`span` prints the first and last record the files hold. With --since, it
reports LOG LOSS when the first record is newer than that time, and a LOG GAP
for every stretch after it longer than --gap-hours with no record at all: the
logs cannot show what happened in either.

JSON (--json): `lines` prints one object per line,
{"time": "YYYY-MM-DD HH:MM:SS", "level": str, "module": str, "message": str,
"request_id": str|null, "user_id": str|null, "exception": str|null};
`span` prints {"first": str|null, "last": str|null, "files": int, "since": str|null,
"log_loss": bool, "gaps": [{"from": str, "to": str, "hours": float}]}.

Examples:
    scripts/gateway_log.py lines --since "2026-12-10 14:00" --until "2026-12-10 15:00"
    scripts/gateway_log.py lines --level WARNING --since "2026-12-04"
    scripts/gateway_log.py lines --level ERROR --json | jq -r .message
    scripts/gateway_log.py span --since "2026-12-04 00:00"
"""

from __future__ import annotations

import json
import sys
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Literal, get_args

import tyro

MESSAGE_CHARS = 200
Level = Literal["TRACE", "DEBUG", "INFO", "SUCCESS", "WARNING", "ERROR", "CRITICAL"]
LEVELS: list[str] = list(get_args(Level))
Time = Annotated[str | None, tyro.conf.arg(metavar="TIME")]


@dataclass
class Lines:
    """Print records one per line."""

    since: Time = None
    """Only records at or after this UTC time ("YYYY-MM-DD" or "YYYY-MM-DD HH:MM[:SS]")."""
    until: Time = None
    """Only records before this UTC time, same forms as --since."""
    level: Level = "TRACE"
    """Only records at this level or above."""
    json: bool = False
    """One JSON object per record instead of tab-separated text."""
    logs: Path = Path("data/logs")
    """Directory holding the gateway*.jsonl files."""


@dataclass
class Span:
    """Print the first and last record the logs hold, and where they are missing."""

    since: Time = None
    """UTC time the logs should reach back to; a first record after it is LOG LOSS."""
    gap_hours: float = 6.0
    """A stretch after --since this long with no record is a LOG GAP."""
    json: bool = False
    """Print one JSON object instead of text."""
    logs: Path = Path("data/logs")
    """Directory holding the gateway*.jsonl files."""


def log_files(logs: Path) -> list[Path]:
    """Oldest first: rotated files carry their start time in the name, gateway.jsonl is the live one."""
    rotated = sorted(logs.glob("gateway.*.jsonl"))
    live = logs / "gateway.jsonl"
    return rotated + ([live] if live.exists() else [])


def parse_time(text: str) -> datetime:
    return datetime.fromisoformat(text).replace(tzinfo=UTC)


def records(path: Path) -> Iterator[dict]:
    with path.open(encoding="utf-8", errors="replace") as f:
        for line in f:
            try:
                yield json.loads(line)["record"]
            except (ValueError, KeyError, TypeError):
                continue


def record_time(record: dict) -> datetime:
    return datetime.fromtimestamp(record["time"]["timestamp"], UTC)


def first_time(path: Path) -> datetime | None:
    return next((record_time(r) for r in records(path)), None)


def records_between(files: list[Path], since: datetime | None, until: datetime | None) -> Iterator[dict]:
    """Records in [since, until), skipping whole files that end before since or start after until."""
    starts = [first_time(p) for p in files]
    for i, path in enumerate(files):
        next_start = starts[i + 1] if i + 1 < len(starts) else None
        if since and next_start and next_start <= since:
            continue
        if until and starts[i] and starts[i] >= until:
            break
        for r in records(path):
            t = record_time(r)
            if (since and t < since) or (until and t >= until):
                continue
            yield r


def show(t: datetime) -> str:
    return t.strftime("%Y-%m-%d %H:%M:%S")


def run_lines(args: Lines) -> None:
    since = parse_time(args.since) if args.since else None
    until = parse_time(args.until) if args.until else None
    min_level = LEVELS.index(args.level)
    for r in records_between(log_files(args.logs), since, until):
        level = r["level"]["name"]
        if level in LEVELS and LEVELS.index(level) < min_level:
            continue
        extra = r.get("extra") or {}
        exc = r.get("exception")
        row = {
            "time": show(record_time(r)),
            "level": level,
            "module": r.get("name") or "",
            "message": " ⏎ ".join(str(r.get("message", "")).splitlines())[:MESSAGE_CHARS],
            "request_id": extra.get("request_id"),
            "user_id": extra.get("user_id"),
            "exception": exc.get("type") if isinstance(exc, dict) else None,
        }
        if args.json:
            print(json.dumps(row))
        else:
            tail = [f"{k}={row[k]}" for k in ("request_id", "user_id", "exception") if row[k]]
            print("\t".join([row["time"], row["level"], row["module"], row["message"], *tail]))


def run_span(args: Span) -> None:
    files = log_files(args.logs)
    first = next((t for t in (first_time(p) for p in files) if t), None)
    since = parse_time(args.since) if args.since else None
    last = None
    gaps: list[tuple[datetime, datetime]] = []
    previous = since
    for r in records_between(files, since, None):
        last = record_time(r)
        if previous and (last - previous).total_seconds() > args.gap_hours * 3600:
            gaps.append((previous, last))
        previous = last
    loss = bool(since and (first is None or first > since))
    if since and last is None:
        gaps.append((since, datetime.now(UTC)))

    if args.json:
        print(
            json.dumps(
                {
                    "first": show(first) if first else None,
                    "last": show(last) if last else None,
                    "files": len(files),
                    "since": show(since) if since else None,
                    "log_loss": loss,
                    "gaps": [
                        {"from": show(a), "to": show(b), "hours": round((b - a).total_seconds() / 3600, 1)}
                        for a, b in gaps
                    ],
                }
            )
        )
        return
    if first is None or last is None:
        print(f"No gateway log records in {args.logs}/gateway*.jsonl{' since ' + show(since) if since else ''}.")
    else:
        print(f"Gateway logs: {len(files)} files, first record {show(first)} UTC, last record {show(last)} UTC.")
    if loss and since:
        print(
            f"LOG LOSS: the logs start after the window start ({show(since)} UTC); "
            "nothing before their first record can be seen, which is not the same as nothing happening."
        )
    for a, b in gaps:
        print(f"LOG GAP: no record from {show(a)} to {show(b)} UTC ({(b - a).total_seconds() / 3600:.1f}h).")


def main() -> None:
    args = tyro.cli(
        Annotated[Lines, tyro.conf.subcommand("lines")] | Annotated[Span, tyro.conf.subcommand("span")],
        description=__doc__,
    )
    try:
        run_lines(args) if isinstance(args, Lines) else run_span(args)
    except BrokenPipeError:
        sys.stderr.close()


if __name__ == "__main__":
    main()
