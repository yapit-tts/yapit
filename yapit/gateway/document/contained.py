"""Work on an untrusted file, in a process of its own with a time and a memory limit."""

import multiprocessing
import os
import resource
import signal
import traceback
from collections.abc import Callable
from contextlib import suppress
from multiprocessing.connection import Connection
from multiprocessing.process import BaseProcess

from loguru import logger

# Forking the gateway would copy the locks its threads hold, and starting Python anew takes seconds to import.
_processes = multiprocessing.get_context("forkserver")
_processes.set_forkserver_preload([__name__])


def run_contained[T](seconds: float, memory: int, task: Callable[..., T], *args: object) -> T:
    """Call `task` in a process of its own and return what it returns, or raise what it raises.

    After `seconds` that process and all it started are killed, and TimeoutError is raised.
    Each of them may hold `memory` bytes; past that, `task` meets a MemoryError.
    MemoryError is raised too when the kernel, short of memory, killed the process.
    """
    receiver, sender = _processes.Pipe(duplex=False)
    process = _processes.Process(target=_work, args=(sender, memory, task, args), daemon=True)
    with sender:
        process.start()
    with receiver:
        try:
            if not receiver.poll(seconds):
                raise TimeoutError(f"not done after {seconds} seconds")
            result, error, logged = receiver.recv()
        except TimeoutError:
            _kill(process)
            raise
        except EOFError as e:
            process.join()
            _kill(process)
            if process.exitcode == -signal.SIGKILL:
                raise MemoryError from e
            raise RuntimeError(f"its process ended without an answer, exit code {process.exitcode}") from e
    process.join()
    for level, message, extra in logged:
        logger.bind(**extra).log(level, message)
    if error:
        raise error
    return result


def _kill(process: BaseProcess) -> None:
    """Kill the process and all it started."""
    assert process.pid
    process.kill()  # it may not lead its group yet
    with suppress(ProcessLookupError):
        os.killpg(process.pid, signal.SIGKILL)
    process.join()


def _work(sender: Connection, memory: int, task: Callable[..., object], args: tuple) -> None:
    os.setsid()
    resource.setrlimit(resource.RLIMIT_DATA, (memory, memory))
    logged: list[tuple[str, str, dict]] = []
    logger.remove()
    logger.add(lambda m: logged.append((m.record["level"].name, m.record["message"], m.record["extra"])))
    try:
        sender.send((task(*args), None, logged))
        return
    except MemoryError:
        pass  # answered below, once this error's traceback no longer keeps alive all that filled the memory
    except Exception as e:
        e.add_note(traceback.format_exc())
        sender.send((None, e, logged))
        return
    sender.send((None, MemoryError(), logged))
