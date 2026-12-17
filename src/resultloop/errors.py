"""Typed errors, the fixed sentences, and the handlers that turn errors into
the one error body ``{message}`` (BR5.6; functional-spec "Errors").

The handlers run inside the request middleware and the CORS middleware, so
every error answer carries ``X-Request-ID`` and the allow header
(reliability-design "Unexpected failures").
"""

from __future__ import annotations

import logging
from collections.abc import MutableMapping
from typing import Any, cast

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from resultloop.logging_setup import log_event

logger = logging.getLogger("resultloop.error")

LOAD_PATH = "/results/load"

# The 500 sentence per route (functional-spec "Errors").
LOAD_FAILED_MESSAGE = "The file could not be loaded. Nothing was changed."  # BR4.2
SERVER_FAILED_MESSAGE = "The server could not complete the request."
NOT_FOUND_MESSAGE = "Not found."
METHOD_NOT_ALLOWED_MESSAGE = "Method not allowed."
INVALID_REQUEST_MESSAGE = "The request was not valid."
NOT_IMPLEMENTED_MESSAGE = "Not implemented yet"  # BR5.2
MODE_MESSAGE = "A load must say whether to clear existing results or add on top."  # BR7.1


class StorageError(Exception):
    """Any database failure, including "database is locked" after the busy timeout.

    The message is a fixed sentence for logs, never the driver's text, so no
    stored value can leak through it.
    """


class LoadRefused(Exception):
    """A file refused before anything is stored (BR1.1, BR1.6).

    ``close_connection`` is set when the body was too large to drain (over the
    50 MB ceiling, R-11): the answer asks the server to close the connection.
    """

    def __init__(self, status_code: int, message: str, *, close_connection: bool = False) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.message = message
        self.close_connection = close_connection


def route_template(scope: MutableMapping[str, Any]) -> str:
    """The matched route's template, or ``unmatched`` (observability-design)."""
    route = scope.get("route")
    return getattr(route, "path", None) or "unmatched"


def failure_message(scope: MutableMapping[str, Any]) -> str:
    """The 500 sentence chosen by the matched route."""
    return LOAD_FAILED_MESSAGE if route_template(scope) == LOAD_PATH else SERVER_FAILED_MESSAGE


def request_id_of(scope: MutableMapping[str, Any]) -> str | None:
    return scope.get("state", {}).get("request_id")


def error_body(
    status_code: int, message: str, headers: dict[str, str] | None = None
) -> JSONResponse:
    return JSONResponse({"message": message}, status_code=status_code, headers=headers)


def log_error(scope: MutableMapping[str, Any], exc: BaseException, message: str) -> None:
    log_event(
        logger,
        logging.ERROR,
        "error",
        request_id=request_id_of(scope),
        error_type=type(exc).__name__,
        message=message,
    )


async def _load_refused(_request: Request, exc: Exception) -> JSONResponse:
    refused = cast(LoadRefused, exc)
    headers = {"Connection": "close"} if refused.close_connection else None
    return error_body(refused.status_code, refused.message, headers)


async def _storage_error(request: Request, exc: Exception) -> JSONResponse:
    message = failure_message(request.scope)
    log_error(request.scope, exc, message)
    return error_body(500, message)


async def _http_exception(_request: Request, exc: Exception) -> JSONResponse:
    http_exc = cast(StarletteHTTPException, exc)
    messages = {404: NOT_FOUND_MESSAGE, 405: METHOD_NOT_ALLOWED_MESSAGE}
    message = messages.get(http_exc.status_code, SERVER_FAILED_MESSAGE)
    return error_body(http_exc.status_code, message, dict(http_exc.headers or {}))


async def _validation_error(_request: Request, _exc: Exception) -> JSONResponse:
    # Never lists the received input.
    return error_body(400, INVALID_REQUEST_MESSAGE)


def register_handlers(app: FastAPI) -> None:
    app.add_exception_handler(LoadRefused, _load_refused)
    app.add_exception_handler(StorageError, _storage_error)
    app.add_exception_handler(StarletteHTTPException, _http_exception)
    app.add_exception_handler(RequestValidationError, _validation_error)
