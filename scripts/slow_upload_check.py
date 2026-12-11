# /// script
# requires-python = ">=3.11"
# dependencies = ["tyro"]
# ///
"""Upload a body slowly through prod's Traefik and nginx config, and say how it ended.

Starts Traefik (v3.6, the given static config) in front of the frontend's
nginx.conf in front of a stand-in gateway that counts the bytes it receives,
all on a scratch Docker network removed on exit. Then POSTs to
/api/v1/documents/prepare/upload at a fixed rate, or with --stall sends a
prefix of the body and then nothing, and reports the status and the time.

Needs docker and the traefik:v3.6, nginx:alpine and python:3.12-slim images.

JSON schema (--json):

    {"config": "str", "size_bytes": int, "rate_bytes_per_s": int, "stall": bool,
     "status": int | null, "seconds": float, "bytes_sent": int,
     "bytes_at_gateway": int | null, "traefik_status": int | null,
     "traefik_ms": int | null}

`status` is what the client received, null when the connection closed without
a response; `bytes_at_gateway` is null when the request never reached the
gateway; `traefik_status` and `traefik_ms` are DownstreamStatus and Duration
from Traefik's access log line for the upload, the fields prod's log shows.

Examples:
    uv run scripts/slow_upload_check.py
    git show main:docker/traefik/traefik.yml > /tmp/old.yml
    uv run scripts/slow_upload_check.py --traefik-config /tmp/old.yml --json
    uv run scripts/slow_upload_check.py --stall
"""

from __future__ import annotations

import json
import os
import secrets
import signal
import socket
import subprocess
import sys
import tempfile
import time
from dataclasses import asdict, dataclass
from pathlib import Path

import tyro

REPO = Path(__file__).resolve().parent.parent
UPLOAD_PATH = "/api/v1/documents/prepare/upload"

ROUTE = """\
http:
  routers:
    frontend:
      rule: PathPrefix(`/`)
      entryPoints: [websecure]
      service: frontend
  services:
    frontend:
      loadBalancer:
        servers:
          - url: http://frontend:8080
"""

GATEWAY = """\
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def do_GET(self):
        self.reply({"ok": True})

    def do_POST(self):
        remaining, received = int(self.headers.get("Content-Length", 0)), 0
        while remaining:
            chunk = self.rfile.read(min(remaining, 1 << 16))
            if not chunk:
                break
            received += len(chunk)
            remaining -= len(chunk)
        self.reply({"bytes": received})

    def reply(self, body):
        data = json.dumps(body).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

ThreadingHTTPServer(("0.0.0.0", 8000), Handler).serve_forever()
"""


@dataclass
class Args:
    traefik_config: Path = REPO / "docker/traefik/traefik.yml"
    """Traefik static config to run, as prod mounts it."""
    size_mb: float = 8.0
    """Size of the uploaded body in MiB."""
    rate_kb: int = 100
    """Upload rate in KiB/s."""
    stall: bool = False
    """Send the first 64 KiB of the body, then nothing until the connection ends."""
    json: bool = False
    """Print the result as JSON."""


@dataclass
class Result:
    config: str
    size_bytes: int
    rate_bytes_per_s: int
    stall: bool
    status: int | None
    seconds: float
    bytes_sent: int
    bytes_at_gateway: int | None
    traefik_status: int | None
    traefik_ms: int | None


def docker(*argv: str) -> str:
    return subprocess.run(["docker", *argv], check=True, capture_output=True, text=True).stdout.strip()


def start_stack(config: Path, scratch: Path, tag: str) -> int:
    (scratch / "dynamic").mkdir()
    (scratch / "dynamic/route.yml").write_text(ROUTE)
    (scratch / "gateway.py").write_text(GATEWAY)
    network = f"slowup-{tag}"
    docker("network", "create", network)
    run = ["run", "-d", "--network", network]
    docker(
        *run,
        "--name",
        f"slowup-gateway-{tag}",
        "--network-alias",
        "gateway",
        "-v",
        f"{scratch / 'gateway.py'}:/gateway.py:ro",
        "python:3.12-slim",
        "python",
        "-u",
        "/gateway.py",
    )
    docker(
        *run,
        "--name",
        f"slowup-frontend-{tag}",
        "--network-alias",
        "frontend",
        "-v",
        f"{REPO / 'frontend/nginx.conf'}:/etc/nginx/conf.d/default.conf:ro",
        "nginx:alpine",
    )
    docker(
        *run,
        "--name",
        f"slowup-traefik-{tag}",
        "-p",
        "127.0.0.1::443",
        "-v",
        f"{config.resolve()}:/etc/traefik/traefik.yml:ro",
        "-v",
        f"{scratch / 'dynamic'}:/etc/traefik/dynamic:ro",
        "traefik:v3.6",
    )
    port = int(docker("port", f"slowup-traefik-{tag}", "443/tcp").rsplit(":", 1)[1])
    wait_until_routed(port)
    return port


def wait_until_routed(port: int) -> None:
    # Traefik reports no readiness for a file-provider route, so poll it; 30 s is a backstop.
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=2) as s:
                s.sendall(b"GET /api/health HTTP/1.1\r\nHost: yapit.md\r\nConnection: close\r\n\r\n")
                if s.recv(64).startswith(b"HTTP/1.1 200"):
                    return
        except OSError:
            pass
        time.sleep(0.5)
    raise SystemExit("Traefik never routed /api/health to the stand-in gateway; see `docker logs slowup-traefik-*`.")


def stop_stack(tag: str) -> None:
    for name in ("traefik", "frontend", "gateway"):
        subprocess.run(["docker", "rm", "-f", f"slowup-{name}-{tag}"], check=False, capture_output=True)
    subprocess.run(["docker", "network", "rm", f"slowup-{tag}"], check=False, capture_output=True)


def traefik_access(tag: str) -> tuple[int | None, int | None]:
    logs = subprocess.run(
        ["docker", "logs", f"slowup-traefik-{tag}"], check=False, capture_output=True, text=True
    ).stdout
    for line in logs.splitlines():
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if entry.get("RequestPath") == UPLOAD_PATH:
            return entry.get("DownstreamStatus"), round(entry["Duration"] / 1e6)
    return None, None


def upload(port: int, size: int, rate: int, stall: bool) -> tuple[int | None, float, int, int | None]:
    """POST `size` bytes at `rate` bytes/s; return status, seconds, bytes sent, bytes the gateway counted."""
    head = (
        f"POST {UPLOAD_PATH} HTTP/1.1\r\nHost: yapit.md\r\nContent-Type: application/pdf\r\n"
        f"Content-Length: {size}\r\nConnection: close\r\n\r\n"
    ).encode()
    chunk = max(rate // 10, 1)
    sent = 0
    s = socket.create_connection(("127.0.0.1", port))
    t0 = time.monotonic()
    try:
        s.sendall(head)
        limit = min(size, 64 * 1024) if stall else size
        while sent < limit:
            n = min(chunk, limit - sent)
            s.sendall(b"\0" * n)
            sent += n
            time.sleep(max(0.0, t0 + sent / rate - time.monotonic()))
    except OSError:
        pass
    s.settimeout(None)
    response = b""
    try:
        while data := s.recv(65536):
            response += data
    except OSError:
        pass
    seconds = time.monotonic() - t0
    s.close()
    if not response.startswith(b"HTTP/"):
        return None, seconds, sent, None
    status = int(response.split(b" ", 2)[1])
    body = response.split(b"\r\n\r\n", 1)[-1]
    try:
        at_gateway = json.loads(body)["bytes"]
    except (ValueError, KeyError, TypeError):
        at_gateway = None
    return status, seconds, sent, at_gateway


def main(args: Args) -> None:
    size, rate = int(args.size_mb * 1024 * 1024), args.rate_kb * 1024
    tag = secrets.token_hex(4)
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))
    with tempfile.TemporaryDirectory() as scratch:
        try:
            port = start_stack(args.traefik_config, Path(scratch), tag)
            status, seconds, sent, at_gateway = upload(port, size, rate, args.stall)
            traefik_status, traefik_ms = traefik_access(tag)
        finally:
            stop_stack(tag)
    result = Result(
        str(args.traefik_config),
        size,
        rate,
        args.stall,
        status,
        round(seconds, 1),
        sent,
        at_gateway,
        traefik_status,
        traefik_ms,
    )
    if args.json:
        print(json.dumps(asdict(result)))
        return
    color = sys.stdout.isatty() and "NO_COLOR" not in os.environ
    ok = status == 200 and at_gateway == size
    word = "reached" if ok else "failed"
    if color:
        word = f"\033[{'32' if ok else '31'}m{word}\033[0m"
    print(
        f"{word}: status {status} after {result.seconds} s, {sent} of {size} bytes sent, "
        f"{at_gateway if at_gateway is not None else 'none'} at the gateway; "
        f"Traefik logged {traefik_status} after {traefik_ms} ms"
    )


if __name__ == "__main__":
    main(tyro.cli(Args, description=__doc__))
