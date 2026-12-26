"""`scripts/timescale_jobs.py` tells the health report whether the metrics DB's
background jobs (aggregate refreshes, retention) still run.

The CSVs here have the shape `make sync-metrics` exports, taken from a real
TimescaleDB (timescale/timescaledb:latest-pg16, 2026-12-11) in which a procedure
raising an exception was scheduled; the job-history row with no error code is what
TimescaleDB writes for a run cut off by a database restart.
"""

import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

from tests.deadline import NEVER_S

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "timescale_jobs.py"

JOBS_HEADER = (
    "job_id,application_name,proc_name,hypertable_name,schedule_interval,scheduled,job_status,last_run_status,"
    "last_run_started_at,last_successful_finish,last_run_duration,next_start,total_runs,total_successes,total_failures"
)


def ts(hours_ago: float) -> str:
    return (datetime.now(UTC) - timedelta(hours=hours_ago)).strftime("%Y-%m-%d %H:%M:%S.%f+00")


def run(tmp_path: Path, jobs: list[str], errors: list[str]) -> str:
    (tmp_path / "jobs.csv").write_text("\n".join([JOBS_HEADER, *jobs]) + "\n")
    (tmp_path / "errors.csv").write_text(
        "\n".join(["job_id,proc_name,start_time,finish_time,sqlerrcode,err_message", *errors]) + "\n"
    )
    done = subprocess.run(
        [sys.executable, str(SCRIPT), "--jobs", str(tmp_path / "jobs.csv"), "--errors", str(tmp_path / "errors.csv")],
        capture_output=True,
        text=True,
        timeout=NEVER_S,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    return done.stdout


TELEMETRY_FAILED = f"1,Telemetry Reporter [1],policy_telemetry,,24:00:00,t,Scheduled,Failed,{ts(2)},-infinity,00:00:00.014563,{ts(-22)},1,0,1"
RETENTION_OK = f"1000,Retention Policy [1000],policy_retention,metrics_event,1 day,t,Scheduled,Success,{ts(3)},{ts(3)},00:00:00.012253,{ts(-21)},7,7,0"
REFRESH_OK = f"1001,Refresh Continuous Aggregate Policy [1001],policy_refresh_continuous_aggregate,_materialized_hypertable_2,01:00:00,t,Scheduled,Success,{ts(1)},{ts(1)},00:00:00.0188,{ts(0)},150,149,1"


def test_jobs_that_succeed_are_ok_and_telemetry_is_not_ours(tmp_path: Path) -> None:
    out = run(
        tmp_path,
        [TELEMETRY_FAILED, RETENTION_OK, REFRESH_OK],
        [
            f"1,policy_telemetry,{ts(2)},{ts(2)},,",
            # Last month's failure, outside the window.
            f'1001,policy_refresh_continuous_aggregate,{ts(400)},{ts(400)},XX000,"old, ""gone"""',
            f"1000,policy_retention,2000-01-01 00:00:00+00,{ts(5)},,",
        ],
    )
    assert "Telemetry" not in out
    assert "✅ OK:" in out
    assert "FAILING" not in out
    assert "Retention Policy [1000]: 1" in out


def test_a_failing_job_is_named_with_its_latest_error(tmp_path: Path) -> None:
    refresh_failing = REFRESH_OK.replace(",Success,", ",Failed,", 1)
    out = run(
        tmp_path,
        [RETENTION_OK, refresh_failing],
        [
            f'1001,policy_refresh_continuous_aggregate,{ts(1)},{ts(1)},53100,"could not extend file, ""disk full"""',
            f"1001,policy_refresh_continuous_aggregate,{ts(2)},{ts(2)},53100,earlier",
        ],
    )
    assert "⚠️ FAILING: 1 TimescaleDB job(s) failing" in out
    failing = [line for line in out.splitlines() if line.startswith("  Refresh Continuous Aggregate Policy")]
    assert len(failing) == 1
    assert "failed" in failing[0]
    assert "2 errors in the window" in failing[0]
    assert 'could not extend file, "disk full"' in failing[0]


def test_an_unscheduled_job_is_failing(tmp_path: Path) -> None:
    paused = RETENTION_OK.replace(",t,Scheduled,", ",f,Paused,", 1)
    out = run(tmp_path, [paused], [])
    assert "Retention Policy [1000]: it is not scheduled" in out
