"""`scripts/gateway_log.py` is how the health report reads the synced gateway logs:
one line per record, and the span they cover. Logs that start after the report's
window, or fall silent inside it, have lost records, and read as a quiet week
unless flagged. `make sync-logs` never deletes, so the synced files reach back
weeks whatever the window: a gap inside the window is the loss to catch.

The logs here are written by loguru itself, the way the gateway writes them
(`yapit/gateway/logging_config.py`).
"""

import json
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

from loguru import logger

from tests.deadline import NEVER_S

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "gateway_log.py"

LONG = "x" * 150 + "\n" + "y" * 150


def write_log(path: Path, entries: list[tuple[str, str, str, dict]]) -> None:
    """Each entry is (UTC time, level, message, extra); an `exception` in extra is logged as the record's exception."""
    sink = logger.add(path, format="{message}", serialize=True, level="TRACE")
    try:
        for when, level, message, extra in entries:
            t = datetime.fromisoformat(when).replace(tzinfo=UTC)
            bound = dict(extra)
            exc = bound.pop("exception", None)
            logger.patch(lambda r, t=t: r.update(time=t)).opt(exception=exc).bind(**bound).log(level, message)  # ty: ignore[invalid-argument-type]
    finally:
        logger.remove(sink)


def run(logs: Path, *args: str) -> str:
    done = subprocess.run(
        [sys.executable, str(SCRIPT), *args, "--logs", str(logs)],
        capture_output=True,
        text=True,
        timeout=NEVER_S,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    return done.stdout


def logs(tmp_path: Path) -> Path:
    # Written newest first, so only the names can put them in order.
    write_log(
        tmp_path / "gateway.jsonl",
        [
            ("2026-12-10 14:00:01", "ERROR", "boom", {"request_id": "r2", "user_id": "u9"}),
            ("2026-12-10 15:30:00", "ERROR", "crashed", {"exception": ValueError("bad")}),
        ],
    )
    write_log(
        tmp_path / "gateway.2026-12-03_09-00-00_000000.jsonl",
        [
            ("2026-12-03 09:00:00", "INFO", "started", {}),
            ("2026-12-03 10:00:00", "WARNING", "slow\nsecond line", {"request_id": "r1"}),
        ],
    )
    write_log(tmp_path / "gateway.2026-12-01_00-00-00_000000.jsonl", [("2026-12-01 00:00:00", "INFO", LONG, {})])
    return tmp_path


def test_lines_print_one_record_per_line_oldest_file_first(tmp_path: Path) -> None:
    assert run(logs(tmp_path), "lines").splitlines() == [
        f"2026-12-01 00:00:00\tINFO\t{__name__}\t{'x' * 150} ⏎ {'y' * 47}",
        f"2026-12-03 09:00:00\tINFO\t{__name__}\tstarted",
        f"2026-12-03 10:00:00\tWARNING\t{__name__}\tslow ⏎ second line\trequest_id=r1",
        f"2026-12-10 14:00:01\tERROR\t{__name__}\tboom\trequest_id=r2\tuser_id=u9",
        f"2026-12-10 15:30:00\tERROR\t{__name__}\tcrashed\texception=ValueError",
    ]


def test_lines_slice_by_time_and_level(tmp_path: Path) -> None:
    out = run(
        logs(tmp_path), "lines", "--since", "2026-12-03 09:30", "--until", "2026-12-10 15:00", "--level", "WARNING"
    )
    assert [line.split("\t")[3] for line in out.splitlines()] == ["slow ⏎ second line", "boom"]
    rows = [json.loads(line) for line in run(tmp_path, "lines", "--level", "ERROR", "--json").splitlines()]
    assert rows[0] == {
        "time": "2026-12-10 14:00:01",
        "level": "ERROR",
        "module": __name__,
        "message": "boom",
        "request_id": "r2",
        "user_id": "u9",
        "exception": None,
    }
    assert rows[1]["exception"] == "ValueError"


def test_span_flags_a_silence_inside_the_window(tmp_path: Path) -> None:
    span = json.loads(run(logs(tmp_path), "span", "--since", "2026-12-04", "--json"))
    assert span == {
        "first": "2026-12-01 00:00:00",
        "last": "2026-12-10 15:30:00",
        "files": 3,
        "since": "2026-12-04 00:00:00",
        "log_loss": False,
        "gaps": [{"from": "2026-12-04 00:00:00", "to": "2026-12-10 14:00:01", "hours": 158.0}],
    }
    text = run(tmp_path, "span", "--since", "2026-12-10 13:00")
    assert "LOG LOSS" not in text
    assert "LOG GAP" not in text


def test_span_flags_logs_that_start_after_the_window(tmp_path: Path) -> None:
    logs(tmp_path)
    for rotated in tmp_path.glob("gateway.2026-*.jsonl"):
        rotated.unlink()
    text = run(tmp_path, "span", "--since", "2026-12-10 12:00")
    assert "first record 2026-12-10 14:00:01 UTC" in text
    assert "LOG LOSS" in text


def test_span_flags_no_logs_at_all(tmp_path: Path) -> None:
    span = json.loads(run(tmp_path, "span", "--since", "2026-12-04", "--json"))
    assert span["log_loss"] is True
    assert span["gaps"][0]["from"] == "2026-12-04 00:00:00"
