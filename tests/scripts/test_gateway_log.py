"""`scripts/gateway_log.py` is how the health report reads the synced gateway logs:
one line per record, and the span they cover. A log that starts after the
report's window has lost records, and reads as a quiet week unless flagged.

The logs here are written by loguru itself, the way the gateway writes them
(`yapit/gateway/logging_config.py`).
"""

import json
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

from loguru import logger

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "gateway_log.py"


def write_log(path: Path, entries: list[tuple[str, str, str, dict]]) -> None:
    sink = logger.add(path, format="{message}", serialize=True, level="TRACE")
    try:
        for when, level, message, extra in entries:
            t = datetime.fromisoformat(when).replace(tzinfo=UTC)
            logger.patch(lambda r, t=t: r.update(time=t)).bind(**extra).log(level, message)  # ty: ignore[invalid-argument-type]
    finally:
        logger.remove(sink)


def run(logs: Path, *args: str) -> str:
    done = subprocess.run(
        [sys.executable, str(SCRIPT), *args, "--logs", str(logs)],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    return done.stdout


def logs(tmp_path: Path) -> Path:
    write_log(
        tmp_path / "gateway.2026-12-03_09-00-00_000000.jsonl",
        [
            ("2026-12-03 09:00:00", "INFO", "started", {}),
            ("2026-12-03 10:00:00", "WARNING", "slow\nsecond line", {"request_id": "r1"}),
        ],
    )
    write_log(
        tmp_path / "gateway.jsonl",
        [
            ("2026-12-10 14:00:01", "ERROR", "boom", {"request_id": "r2", "user_id": "u9"}),
            ("2026-12-10 15:30:00", "INFO", "fine", {}),
        ],
    )
    return tmp_path


def test_lines_print_one_record_per_line_oldest_file_first(tmp_path: Path) -> None:
    assert run(logs(tmp_path), "lines").splitlines() == [
        f"2026-12-03 09:00:00\tINFO\t{__name__}\tstarted",
        f"2026-12-03 10:00:00\tWARNING\t{__name__}\tslow ⏎ second line\trequest_id=r1",
        f"2026-12-10 14:00:01\tERROR\t{__name__}\tboom\trequest_id=r2\tuser_id=u9",
        f"2026-12-10 15:30:00\tINFO\t{__name__}\tfine",
    ]


def test_lines_slice_by_time_and_level(tmp_path: Path) -> None:
    out = run(
        logs(tmp_path), "lines", "--since", "2026-12-03 09:30", "--until", "2026-12-10 15:00", "--level", "WARNING"
    )
    assert [line.split("\t")[3] for line in out.splitlines()] == ["slow ⏎ second line", "boom"]
    rows = [json.loads(line) for line in run(tmp_path, "lines", "--level", "ERROR", "--json").splitlines()]
    assert rows == [
        {
            "time": "2026-12-10 14:00:01",
            "level": "ERROR",
            "module": __name__,
            "message": "boom",
            "request_id": "r2",
            "user_id": "u9",
            "exception": None,
        }
    ]


def test_span_flags_logs_that_start_after_the_window(tmp_path: Path) -> None:
    logs(tmp_path)
    covered = json.loads(run(tmp_path, "span", "--since", "2026-12-04", "--json"))
    assert covered == {
        "first": "2026-12-03 09:00:00",
        "last": "2026-12-10 15:30:00",
        "files": 2,
        "since": "2026-12-04 00:00:00",
        "log_loss": False,
    }
    (tmp_path / "gateway.2026-12-03_09-00-00_000000.jsonl").unlink()
    text = run(tmp_path, "span", "--since", "2026-12-04")
    assert "first record 2026-12-10 14:00:01 UTC" in text
    assert "LOG LOSS" in text


def test_span_flags_no_logs_at_all(tmp_path: Path) -> None:
    assert json.loads(run(tmp_path, "span", "--since", "2026-12-04", "--json"))["log_loss"] is True
