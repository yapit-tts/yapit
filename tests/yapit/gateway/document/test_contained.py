"""Work in a process of its own: what comes back from it, and what ends it."""

import os
import select
import signal
import subprocess
from pathlib import Path

import pytest
from loguru import logger

from yapit.gateway.document.contained import run_contained

MB = 2**20


def shout(word: str) -> str:
    logger.warning("shouting {word}", word=word)
    return word.upper()


def refuse(word: str) -> None:
    logger.error("refusing {word}", word=word)
    raise ValueError(f"no {word}")


def one_large_piece() -> int:
    return len(bytes(1024 * MB))


def many_small_pieces() -> int:
    return len([[] for _ in range(1024 * MB)])


def die() -> None:
    os._exit(3)


def be_killed() -> None:
    os.kill(os.getpid(), signal.SIGKILL)


def start_another_and_hang(pipe: Path) -> None:
    with pipe.open("w") as out:
        subprocess.run(["sh", "-c", "echo started; while :; do read _ || :; done"], stdout=out, check=True)


@pytest.fixture
def gateway_log():
    messages: list[tuple[str, str, dict]] = []
    sink = logger.add(lambda m: messages.append((m.record["level"].name, m.record["message"], m.record["extra"])))
    yield messages
    logger.remove(sink)


def test_what_the_task_returns_and_logs_comes_back(gateway_log):
    assert run_contained(60, 1024 * MB, shout, "hello") == "HELLO"
    assert gateway_log == [("WARNING", "shouting hello", {"word": "hello"})]


def test_what_the_task_raises_comes_back_with_where_it_was_raised(gateway_log):
    with pytest.raises(ValueError, match="no dice") as refusal:
        run_contained(60, 1024 * MB, refuse, "dice")

    assert "in refuse" in refusal.value.__notes__[0]
    assert gateway_log == [("ERROR", "refusing dice", {"word": "dice"})]


@pytest.mark.parametrize("task", [one_large_piece, many_small_pieces])
def test_a_task_past_its_memory_ends_in_a_memory_error(task):
    with pytest.raises(MemoryError):
        run_contained(60, 512 * MB, task)


def test_past_its_time_a_task_is_killed_with_what_it_started(tmp_path):
    pipe = tmp_path / "pipe"
    os.mkfifo(pipe)
    with open(os.open(pipe, os.O_RDONLY | os.O_NONBLOCK), "rb", buffering=0) as reader:
        with pytest.raises(TimeoutError):
            run_contained(5, 1024 * MB, start_another_and_hang, pipe)

        assert reader.read(100) == b"started\n"
        # The pipe ends when the last process holding it has.
        assert select.select([reader], [], [], 30)[0], "what the task started still runs"
        assert reader.read(100) == b""


def test_a_task_whose_process_dies_is_an_error():
    with pytest.raises(RuntimeError, match="without an answer, exit code 3"):
        run_contained(60, 1024 * MB, die)


def test_a_process_the_kernel_killed_is_a_memory_error():
    with pytest.raises(MemoryError):
        run_contained(60, 1024 * MB, be_killed)
