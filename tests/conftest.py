import functools
import os
from pathlib import Path

from docker.errors import APIError
from dotenv import load_dotenv
from testcontainers.core.config import testcontainers_config
from testcontainers.core.docker_client import DockerClient

_root = Path(__file__).resolve().parent.parent
load_dotenv(_root / ".env")  # secrets (takes precedence)
load_dotenv(_root / ".env.dev")  # non-secret config (fills gaps)

# Ryuk mounts /var/run/docker.sock unless told otherwise; rootless docker's socket is elsewhere.
_docker_host = os.environ.get("DOCKER_HOST", "")
if _docker_host.startswith("unix://") and "TESTCONTAINERS_DOCKER_SOCKET_OVERRIDE" not in os.environ:
    testcontainers_config.ryuk_docker_socket = _docker_host.removeprefix("unix://")

CONTAINER_START_ATTEMPTS = 10


def _past_taken_ports(run):
    """Rootless docker hands out host ports without seeing which ones the host's other processes hold.

    Each attempt is given the next port.
    """

    @functools.wraps(run)
    def attempt(*args, **kwargs):
        for _ in range(CONTAINER_START_ATTEMPTS - 1):
            try:
                return run(*args, **kwargs)
            except APIError as error:
                if "address already in use" not in str(error):
                    raise
        return run(*args, **kwargs)

    return attempt


# Every testcontainer starts through here, the Ryuk container testcontainers starts by itself included.
DockerClient.run = _past_taken_ports(DockerClient.run)
