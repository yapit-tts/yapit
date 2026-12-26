"""A test container's start when docker answers it with an error."""

import pytest
from docker.errors import APIError
from docker.models.containers import ContainerCollection
from testcontainers.core.docker_client import DockerClient

# Docker's own words, from rootless docker 29.10.1
PORT_TAKEN = (
    "failed to set up container networking: driver failed programming external connectivity on endpoint x: "
    "error while calling RootlessKit PortManager.AddPort(): listen tcp4 0.0.0.0:33212: bind: address already in use"
)
NO_SUCH_COMMAND = 'failed to create task for container: exec: "nope": executable file not found in $PATH'


@pytest.fixture
def docker_answers(monkeypatch):
    """Docker gives these answers to one start after another; what is left was never asked for."""

    def script(*answers):
        left = list(answers)

        def run(*args, **kwargs):
            answer = left.pop(0)
            if isinstance(answer, str):
                raise APIError("500 Server Error", explanation=answer)
            return answer

        monkeypatch.setattr(ContainerCollection, "run", run)
        return left

    return script


def start():
    return DockerClient().run("redis:7-alpine", detach=True, network="bridge")


def test_a_start_that_meets_taken_ports_is_tried_again(docker_answers):
    container = object()
    docker_answers(PORT_TAKEN, PORT_TAKEN, container)
    assert start() is container


def test_any_other_failure_to_start_fails_at_once(docker_answers):
    left = docker_answers(NO_SUCH_COMMAND, object())
    with pytest.raises(APIError, match="executable file not found"):
        start()
    assert len(left) == 1


def test_a_start_that_only_ever_meets_taken_ports_fails_with_dockers_error(docker_answers):
    docker_answers(*[PORT_TAKEN] * 1000)
    with pytest.raises(APIError, match="address already in use"):
        start()
