#!/usr/bin/env -S uv run --script --quiet
# /// script
# requires-python = ">=3.11"
# dependencies = ["tyro"]
# ///
"""Health of the metrics DB's TimescaleDB background jobs, from the CSVs `make sync-metrics` writes.

The jobs keep the metrics alive: continuous aggregate refreshes fill
metrics_hourly and metrics_daily, retention policies bound the disk. A job whose
last run failed, that is no longer scheduled, or that logged errors in the
window, is FAILING; a run TimescaleDB records with no error code was cut off,
as a database restart does, and is listed apart. TimescaleDB's own telemetry job, which reports usage to
Timescale and fails wherever it has no route out, is left out. Times are UTC.

Examples:
    scripts/timescale_jobs.py
    scripts/timescale_jobs.py --hours 24
"""

from __future__ import annotations

import csv
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

import tyro


@dataclass
class Args:
    hours: int = 168
    """Window, in hours back from now, for counting job errors."""
    jobs: Path = Path("data/timescale_jobs.csv")
    """Export of timescaledb_information.jobs joined with job_stats."""
    errors: Path = Path("data/timescale_job_errors.csv")
    """Export of timescaledb_information.job_errors."""


def when(text: str) -> datetime | None:
    return None if text in ("", "-infinity", "infinity") else datetime.fromisoformat(text)


def show(t: datetime | None) -> str:
    return t.astimezone(UTC).strftime("%Y-%m-%d %H:%M") if t else "never"


def main(args: Args) -> None:
    since = datetime.now(UTC) - timedelta(hours=args.hours)
    with args.jobs.open() as f:
        jobs = [j for j in csv.DictReader(f) if j["proc_name"] != "policy_telemetry"]
    with args.errors.open() as f:
        errors = [e for e in csv.DictReader(f) if (t := when(e["finish_time"])) and t >= since]

    print("job_id\tjob\tlast_run_status\tlast_run_started\tlast_success\tnext_start\tfailures/runs")
    failing = []
    interruptions = []
    for job in jobs:
        job_errors = [e for e in errors if e["job_id"] == job["job_id"] and e["sqlerrcode"]]
        interrupted = sum(1 for e in errors if e["job_id"] == job["job_id"] and not e["sqlerrcode"])
        if interrupted:
            interruptions.append(f"  {job['application_name']}: {interrupted}")
        print(
            f"{job['job_id']}\t{job['application_name']}\t{job['last_run_status'] or '-'}"
            f"\t{show(when(job['last_run_started_at']))}\t{show(when(job['last_successful_finish']))}"
            f"\t{show(when(job['next_start']))}\t{job['total_failures'] or 0}/{job['total_runs'] or 0}"
        )
        why = []
        if job["last_run_status"] == "Failed":
            why.append(f"its last run, {show(when(job['last_run_started_at']))}, failed")
        if job["scheduled"] != "t":
            why.append("it is not scheduled")
        if job_errors:
            latest = max(job_errors, key=lambda e: e["finish_time"])
            why.append(
                f"{len(job_errors)} errors in the window, the latest {show(when(latest['finish_time']))}: "
                f"{latest['sqlerrcode']} {latest['err_message'][:200]}"
            )
        if why:
            failing.append(f"  {job['application_name']}: " + "; ".join(why))

    print()
    if interruptions:
        print("Runs cut off without an error, as a database restart does (not failures on their own):")
        print("\n".join(interruptions))
    if failing:
        print(f"⚠️ FAILING — {len(failing)} TimescaleDB job(s) failing:")
        print("\n".join(failing))
    else:
        print(f"✅ OK — every job's last run succeeded and none logged an error since {show(since)}.")


if __name__ == "__main__":
    main(tyro.cli(Args, description=__doc__))
