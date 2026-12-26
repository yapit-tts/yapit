"""Logging configuration: loguru setup, standard logging interception, request context."""

import logging
import math
import sys
import time
import uuid
from collections.abc import Callable, Hashable
from pathlib import Path
from typing import Any

from fastapi import Request
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from loguru import logger
from starlette.types import ASGIApp, Receive, Scope, Send

from yapit.gateway.exceptions import APIError
from yapit.gateway.metrics import log_error

VALIDATION_WARNING_INTERVAL_S = 60.0


class InterceptHandler(logging.Handler):
    """Route standard library logging to loguru."""

    def emit(self, record: logging.LogRecord) -> None:
        # Get corresponding loguru level
        try:
            level = logger.level(record.levelname).name
        except ValueError:
            level = record.levelno

        # Find caller frame (skip logging internals)
        frame, depth = sys._getframe(), 0
        while frame and (depth == 0 or frame.f_code.co_filename == logging.__file__):
            frame = frame.f_back
            depth += 1

        logger.opt(depth=depth, exception=record.exc_info).log(level, record.getMessage())


def configure_logging(log_dir: Path) -> None:
    """Configure loguru with stdout + JSON file, intercept standard logging."""
    logger.remove()
    logger.add(
        sys.stdout,
        format="<green>{time:YYYY-MM-DD HH:mm:ss}</green> | <level>{level: <8}</level> | <cyan>{name}</cyan>:<cyan>{function}</cyan>:<cyan>{line}</cyan> - <level>{message}</level>",
        level="INFO",
        colorize=True,
    )

    log_dir.mkdir(parents=True, exist_ok=True)
    logger.add(
        log_dir / "gateway.jsonl",
        format="{message}",
        level="INFO",
        serialize=True,
        rotation="100 MB",
        retention=100,
        compression="gz",
    )

    intercept_standard_logging()


def intercept_standard_logging() -> None:
    """Route warnings and worse of the standard library's loggers to loguru, in place of the root logger's handlers."""
    logging.basicConfig(handlers=[InterceptHandler(logging.WARNING)], level=logging.WARNING, force=True)
    # uvicorn's own logging config keeps its messages from the root logger
    logging.getLogger("uvicorn").propagate = True


class RequestContextMiddleware:
    """Raw ASGI middleware that adds request_id to loguru context for log correlation."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return

        request_id = uuid.uuid4().hex[:8]
        scope.setdefault("state", {})["request_id"] = request_id

        with logger.contextualize(request_id=request_id):
            await self.app(scope, receive, send)


def request_context(request: Request) -> dict[str, Any]:
    """Who asked for what, for a log line about a request: user_id is set once authentication ran."""
    return {
        "request_id": getattr(request.state, "request_id", None),
        "user_id": getattr(request.state, "user_id", None),
        "method": request.method,
        "path": request.url.path,
    }


async def api_error_handler(request: Request, exc: APIError) -> JSONResponse:
    logger.bind(**request_context(request), status_code=exc.status_code).warning(f"API error: {exc}")
    return JSONResponse(status_code=exc.status_code, content=exc.to_dict())


class Throttle:
    """Lets one event per key through each interval, and counts the ones it held back in between."""

    def __init__(self, interval_s: float, clock: Callable[[], float] = time.monotonic):
        self.interval_s = interval_s
        self.clock = clock
        self._windows: dict[Hashable, tuple[float, int]] = {}

    def admit(self, key: Hashable) -> int | None:
        """None when the event is held back; otherwise how many were held back since the last one let through."""
        now = self.clock()
        opened, held_back = self._windows.get(key, (-math.inf, 0))
        if now - opened < self.interval_s:
            self._windows[key] = (opened, held_back + 1)
            return None
        self._windows[key] = (now, 0)
        return held_back


validation_refusals = Throttle(VALIDATION_WARNING_INTERVAL_S)


async def validation_error_handler(request: Request, exc: RequestValidationError) -> JSONResponse:
    """Warn of a request refused by validation, at most once per route each interval."""
    route = request.scope.get("route")
    held_back = validation_refusals.admit((request.method, getattr(route, "path", request.url.path)))
    if held_back is not None:
        reason = _validation_reason(exc)
        logger.bind(**request_context(request), status_code=422, reason=reason, held_back=held_back).warning(
            f"Request refused by validation: {reason}"
        )
    return await request_validation_exception_handler(request, exc)


def _validation_reason(exc: RequestValidationError) -> str:
    first = exc.errors()[0]
    return f"{'.'.join(str(part) for part in first['loc'])}: {first['msg']}"


async def unhandled_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    """Log unhandled exceptions with request context."""
    context = request_context(request)
    logger.bind(**context).exception(f"Unhandled exception: {exc}")
    await log_error(f"Unhandled 500: {exc}", **context)
    return JSONResponse(status_code=500, content={"detail": "Internal server error"})
