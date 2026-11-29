import os
from pathlib import Path

from dotenv import load_dotenv
from testcontainers.core.config import testcontainers_config

_root = Path(__file__).resolve().parent.parent
load_dotenv(_root / ".env")  # secrets (takes precedence)
load_dotenv(_root / ".env.dev")  # non-secret config (fills gaps)

# Ryuk mounts /var/run/docker.sock unless told otherwise; rootless docker's socket is elsewhere.
_docker_host = os.environ.get("DOCKER_HOST", "")
if _docker_host.startswith("unix://") and "TESTCONTAINERS_DOCKER_SOCKET_OVERRIDE" not in os.environ:
    testcontainers_config.ryuk_docker_socket = _docker_host.removeprefix("unix://")
