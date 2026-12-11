"""`scripts/proxy_diagnostics.py` gives the health report Traefik's view: every
5xx and slow request, dated in UTC so it lines up with the gateway logs across a
week-long window.
"""

import contextlib
import importlib.util
import io
import json
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "proxy_diagnostics.py"
spec = importlib.util.spec_from_file_location("proxy_diagnostics", SCRIPT)
assert spec and spec.loader
proxy = importlib.util.module_from_spec(spec)
sys.modules["proxy_diagnostics"] = proxy
spec.loader.exec_module(proxy)


def access(start: str, status: int, ms: int, path: str, service: str = "gateway@swarm") -> str:
    return json.dumps(
        {
            "StartUTC": start,
            "DownstreamStatus": status,
            "Duration": ms * 1_000_000,
            "ServiceName": service,
            "RequestMethod": "GET",
            "RequestPath": path,
        }
    )


def test_5xx_and_slow_requests_carry_date_and_zone() -> None:
    lines = [
        "time=2026-12-04 level=info msg=Configuration loaded",
        access("2026-12-04T09:15:02.1Z", 200, 40, "/v1/documents"),
        access("2026-12-09T23:59:59.9Z", 502, 12, "/v1/documents"),
        access("2026-12-10T14:00:00.0Z", 200, 7300, "/assets/index.js", "frontend@swarm"),
    ]
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        proxy.print_traefik(proxy.parse_traefik(lines), plain=True)
    report = out.getvalue()
    assert "requests=3 status: 200:2 502:1" in report
    assert "  5xx: 2026-12-09 23:59 UTC 502 GET /v1/documents (12ms)" in report
    assert "  slow: 2026-12-10 14:00 UTC 7300ms 200 GET /assets/index.js [frontend@swarm]" in report


PRINT_TWO = "print('a'); print('b', flush=True)"


def test_a_fetch_past_its_deadline_says_so() -> None:
    lines = proxy.stream_lines(["timeout", "1", sys.executable, "-c", PRINT_TWO + "; import time; time.sleep(30)"])
    with pytest.raises(TimeoutError):
        list(lines)


def test_a_fetch_cut_off_is_no_quiet_week() -> None:
    lines = proxy.stream_lines([sys.executable, "-c", PRINT_TWO + "; import sys; sys.exit(255)"])
    seen = []
    with pytest.raises(RuntimeError, match="exited 255"):
        seen.extend(lines)
    assert seen == ["a\n", "b\n"]


def test_a_whole_fetch_yields_every_line() -> None:
    assert list(proxy.stream_lines([sys.executable, "-c", PRINT_TWO])) == ["a\n", "b\n"]
