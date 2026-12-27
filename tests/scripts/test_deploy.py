"""What `scripts/deploy.sh` says about the external workers in its log line, its mail and its exit status.

The script runs whole in a scratch checkout, with `ssh`, `scp`, `curl` and `alert-send` replaced on `PATH`.
"""

import os
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
REDIS_URL = "redis://100.64.0.1:6379/0"

# A host is a directory: `pinned.yml` is the compose file it shows, `refuses` what its update command fails with.
# One without a directory cannot be reached. `vps` answers as a stack that needed no update.
SSH = """#!/usr/bin/env bash
while [ "$1" = -o ]; do shift 2; done
host="$HOSTS/$1"; shift
case "$host $*" in
  *"/vps cat >> /opt/yapit/deploys.log") cat >> "$HOSTS/vps/deploys.log" ;;
  *"/vps docker service inspect"*) echo null ;;
  *"/vps bash -s") cat > /dev/null; touch "$HOSTS/vps/pruned" ;;
  *"/vps "*) ;;
  *" cat /etc/yapit/docker-compose.worker.yml")
    [ -d "$host" ] || { echo "ssh: connect to host: Connection timed out" >&2; exit 255; }
    cat "$host/pinned.yml" ;;
  *" sudo -n /run/current-system/sw/bin/yapit-workers-update"*)
    echo "${*#*yapit-workers-update} < $(cat)" >> "$host/updates"
    [ ! -e "$host/interrupts" ] || { kill -TERM "$(cat "$HOSTS/pid")"; exit 130; }
    [ ! -e "$host/refuses" ] || { cat "$host/refuses" >&2; exit 1; } ;;
  *) echo "unexpected ssh: $host $*" >&2; exit 99 ;;
esac
"""
STUBS = {
    "ssh": SSH,
    "scp": "#!/bin/sh\n",
    "curl": """#!/bin/sh\necho '{"commit": "abc"}'\n""",
    "alert-send": """#!/bin/sh\n{ echo "$1"; cat; } > "$HOSTS/mail"\n""",
}


@dataclass
class Deploy:
    status: int
    log: str
    mail: str


class Checkout:
    def __init__(self, root: Path) -> None:
        self.root = root / "checkout"
        self.hosts = root / "hosts"
        self.bin = root / "bin"
        for directory in (self.root / "scripts", self.hosts / "vps", self.bin):
            directory.mkdir(parents=True)
        for name in ("scripts/deploy.sh", "scripts/prune-images.sh", "docker-compose.worker.yml"):
            shutil.copy(REPO / name, self.root / name)
        for name, text in STUBS.items():
            (self.bin / name).write_text(text)
            (self.bin / name).chmod(0o755)
        self.env = os.environ | {
            "PATH": f"{self.bin}:{os.environ['PATH']}",
            "HOSTS": str(self.hosts),
            "GIT_CONFIG_GLOBAL": "/dev/null",
        }
        self.env.pop("GIT_COMMIT", None)
        identity = ["-c", "user.name=t", "-c", "user.email=t@example.com"]
        for command in (["init", "-q"], ["add", "."], [*identity, "commit", "-qm", "faster voices"]):
            subprocess.run(["git", *command], cwd=self.root, env=self.env, check=True)

    def host(self, name: str) -> Path:
        directory = self.hosts / name
        directory.mkdir()
        shutil.copy(REPO / "docker-compose.worker.yml", directory / "pinned.yml")
        return directory

    def deploy(self, worker_hosts: str) -> Deploy:
        (self.root / ".env").write_text(
            f'ENV_MARKER=prod\nVPS_HOST=vps\nWORKER_HOSTS="{worker_hosts}"\nWORKER_REDIS_URL={REDIS_URL}\n'
        )
        done = subprocess.run(
            ["bash", "-c", 'echo $$ > "$HOSTS/pid"; exec bash scripts/deploy.sh'],
            cwd=self.root,
            env=self.env,
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        log = (self.hosts / "vps/deploys.log").read_text()
        assert log.count("\n") == 1, done.stderr
        return Deploy(done.returncode, log, (self.hosts / "mail").read_text())


@pytest.fixture
def checkout(tmp_path: Path) -> Checkout:
    return Checkout(tmp_path)


def test_every_worker_host_updated_is_shipped(checkout: Checkout) -> None:
    pc, cloudbox = checkout.host("pc"), checkout.host("cloudbox")

    run = checkout.deploy("pc:kokoro-gpu,yolo-gpu cloudbox")

    assert run.status == 0
    assert "  shipped  faster voices\n" in run.log
    assert run.mail.startswith("✅ yapit deploy: ")
    assert run.mail.endswith("\nshipped: faster voices")
    assert (pc / "updates").read_text().split() == ["kokoro-gpu", "yolo-gpu", "<", REDIS_URL]
    assert (cloudbox / "updates").read_text().split() == ["<", REDIS_URL]


def test_no_worker_hosts_is_shipped(checkout: Checkout) -> None:
    run = checkout.deploy("")
    assert run.status == 0
    assert "  shipped  faster voices\n" in run.log


def test_hosts_left_behind_are_named_and_the_rest_of_the_deploy_goes_on(checkout: Checkout) -> None:
    (checkout.host("pc") / "refuses").write_text("Pulling\nsudo: a password is required\n")
    stale = checkout.host("stale")
    (stale / "pinned.yml").write_text("services: {}\n")
    (checkout.host("unswitched") / "pinned.yml").unlink()
    cloudbox = checkout.host("cloudbox")

    run = checkout.deploy("pc:yolo-gpu gone:yolo-gpu stale:yolo-gpu unswitched:yolo-gpu cloudbox:kokoro-cpu")

    reason = (
        "workers not updated: pc: sudo: a password is required; gone: ssh failed; "
        "stale: it pins another docker-compose.worker.yml (move the pin in its NixOS config); "
        "unswitched: cannot read /etc/yapit/docker-compose.worker.yml there"
    )
    assert run.status == 1
    assert run.log.endswith(f"  shipped-workers-behind  faster voices  | {reason}\n")
    assert run.mail.startswith("⚠️ yapit deploy: ")
    assert run.mail.endswith(f"\nshipped-workers-behind: faster voices\n{reason}")
    assert not (stale / "updates").exists()
    assert (cloudbox / "updates").exists()
    assert (checkout.hosts / "vps/pruned").exists()


def test_a_deploy_interrupted_during_the_worker_update_is_shipped_workers_behind(checkout: Checkout) -> None:
    (checkout.host("pc") / "interrupts").touch()

    run = checkout.deploy("pc:yolo-gpu cloudbox:kokoro-cpu")

    assert run.status != 0
    reason = "workers not updated: pc and any host after it: cut short"
    assert run.log.endswith(f"  shipped-workers-behind  faster voices  | {reason}\n")
