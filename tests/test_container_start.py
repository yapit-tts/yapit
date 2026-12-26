"""A test container's start when docker answers it with an error."""

from types import SimpleNamespace

import pytest
from docker.errors import APIError
from docker.models.containers import ContainerCollection
from testcontainers.core.config import testcontainers_config
from testcontainers.core.container import DockerContainer

# Docker's own words, from rootless docker 29.10.1
PORT_TAKEN = (
    "failed to set up container networking: driver failed programming external connectivity on endpoint x: "
    "error while calling RootlessKit PortManager.AddPort(): listen tcp4 0.0.0.0:33212: bind: address already in use"
)
NO_SUCH_COMMAND = 'failed to create task for container: exec: "nope": executable file not found in $PATH'
STARTED = SimpleNamespace(short_id="started")


@pytest.fixture
def docker_answers(monkeypatch):
    """Docker gives these answers to one start after another."""
    monkeypatch.setattr(testcontainers_config, "ryuk_disabled", True)

    def script(*answers):
        left = list(answers)

        def run(*args, **kwargs):
            answer = left.pop(0)
            if isinstance(answer, str):
                raise APIError("500 Server Error", explanation=answer)
            return answer

        monkeypatch.setattr(ContainerCollection, "run", run)

    return script


def start():
    return DockerContainer("redis:7-alpine").with_exposed_ports(6379).start().get_wrapped_container()


def test_a_start_that_meets_taken_ports_is_tried_again(docker_answers):
    docker_answers(PORT_TAKEN, PORT_TAKEN, STARTED)
    assert start() is STARTED


def test_any_other_failure_to_start_fails_at_once(docker_answers):
    docker_answers(NO_SUCH_COMMAND, STARTED)
    with pytest.raises(APIError, match="executable file not found"):
        start()
