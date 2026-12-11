"""`scripts/cf_analytics.py` is what the health report knows about the edge.

With Early Hints on, Cloudflare makes an internal subrequest per page view that
answers 504 on a cache miss and never reaches the origin; counted as traffic, they
made a ~10% "504 baseline" out of almost nothing. The report's figures count end
users only, show the subrequests as one labelled line, and date every hourly row.
"""

import contextlib
import importlib.util
import io
import re
import sys
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "cf_analytics.py"
spec = importlib.util.spec_from_file_location("cf_analytics", SCRIPT)
assert spec and spec.loader
cf = importlib.util.module_from_spec(spec)
sys.modules["cf_analytics"] = cf
spec.loader.exec_module(cf)


def test_every_http_query_counts_end_users_but_the_subrequest_line() -> None:
    query = cf.build_query("zone", "2026-12-04T00:00:00Z", "2026-12-11T00:00:00Z", 10)
    groups = re.findall(r"(\w+): httpRequestsAdaptiveGroups\((.*?)\)\s*\{", query, re.DOTALL)
    assert len(groups) > 10
    for alias, args in groups:
        if alias == "subrequests":
            assert 'requestSource_neq: "eyeball"' in args
        else:
            assert 'requestSource: "eyeball"' in args, alias
    assert "httpRequests1dGroups" not in query, "the daily rollup cannot be filtered to end users"


def _group(count: int, **dims: object) -> dict:
    return {"count": count, "dimensions": dims}


DATA = {
    "hourly": [
        {"count": 100, "sum": {"edgeResponseBytes": 2048}, "dimensions": {"datetimeHour": "2026-12-09T23:00:00Z"}},
        {"count": 50, "sum": {"edgeResponseBytes": 1024}, "dimensions": {"datetimeHour": "2026-12-10T14:00:00Z"}},
    ],
    "hourly5xxByIP": [
        _group(1, datetimeHour="2026-12-10T14:00:00Z", clientIP="5.6.7.8", clientCountryName="US"),
        _group(2, datetimeHour="2026-12-10T14:00:00Z", clientIP="1.2.3.4", clientCountryName="DE"),
        *(
            _group(n, datetimeHour="2026-12-09T23:00:00Z", clientIP=f"10.0.0.{n}", clientCountryName="FR")
            for n in (3, 6, 1, 5, 2, 4)
        ),
    ],
    "subrequests": [
        _group(1050, requestSource="earlyHintsCache", edgeResponseStatus=504),
        _group(4, requestSource="earlyHintsCache", edgeResponseStatus=200),
    ],
    "cacheStatus": [
        {"count": 120, "sum": {"edgeResponseBytes": 1024}, "dimensions": {"cacheStatus": "dynamic"}},
        {"count": 20, "sum": {"edgeResponseBytes": 1024}, "dimensions": {"cacheStatus": "hit"}},
        {"count": 10, "sum": {"edgeResponseBytes": 512}, "dimensions": {"cacheStatus": "revalidated"}},
    ],
    "statusCodes": [_group(147, edgeResponseStatus=200), _group(3, edgeResponseStatus=504)],
    "httpVersions": [],
    "topPaths": [],
    "countries": [],
    "errors5xx": [],
    "errors4xx": [],
    "err504byOrigin": [_group(3, originResponseStatus=0)],
    "err504byHost": [],
    "err504byIP": [],
    "dns": [],
}


def plain_report() -> str:
    cf.PLAIN = True
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        for printer in cf.SECTION_PRINTERS.values():
            printer(DATA)
    return out.getvalue()


def test_hourly_rows_carry_their_date_and_zone() -> None:
    report = plain_report()
    assert "  2026-12-09 23:00 UTC\t100\t2.0 KB\t21 5xx\n" in report
    assert "  2026-12-10 14:00 UTC\t50\t1.0 KB\t3 5xx\n" in report


def test_5xx_per_hour_break_down_by_client() -> None:
    report = plain_report()
    assert "  2026-12-10 14:00 UTC\t3 5xx\t1.2.3.4 (DE) 2, 5.6.7.8 (US) 1\n" in report
    assert (
        "  2026-12-09 23:00 UTC\t21 5xx\t10.0.0.6 (FR) 6, 10.0.0.5 (FR) 5, 10.0.0.4 (FR) 4, 10.0.0.3 (FR) 3, "
        "10.0.0.2 (FR) 2, +1 more clients\n"
    ) in report


def test_overview_counts_hits_and_revalidations_as_cached() -> None:
    assert "  requests=150 cached=30(20.0%) bandwidth=3.0 KB cached_bw=1.5 KB(50.0%)\n" in plain_report()


def test_subrequests_are_one_labelled_line_outside_the_figures() -> None:
    report = plain_report()
    lines = [line for line in report.splitlines() if "earlyHintsCache" in line]
    assert len(lines) == 1
    assert "internal subrequests" in lines[0]
    assert "earlyHintsCache=1054 (200:4, 504:1050)" in lines[0]
    assert "5xx=3(2.0%) 504=3(2.0%)" in report
