"""The request middleware (observability-design, reliability-design).

* Makes a new UUID4 ``request_id`` per request (any incoming ``X-Request-ID``
  is ignored, so a caller cannot inject text into the logs) and returns it in
  the ``X-Request-ID`` header, with ``X-Content-Type-Options: nosniff``.
* Logs one ``request`` event with the matched route template, never the raw
  path (``unmatched`` for a 404); ``GET /health`` logs at debug (NFR9.5).
* Is the catch-all for unexpected failures. It sits inside CORS, so its 500
  answer still reaches a cross-origin page (BR5.6).

A pure ASGI middleware, so the load route can stream the request body.
"""

from __future__ import annotations

import logging
import time
import uuid

from starlette.datastructures import MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from resultloop.errors import error_body, failure_message, log_error, route_template
from resultloop.logging_setup import log_event

logger = logging.getLogger("resultloop.request")


class RequestMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        request_id = str(uuid.uuid4())
        scope.setdefault("state", {})["request_id"] = request_id
        started_at = time.perf_counter()
        response: dict[str, int | bool] = {"status": 500, "started": False}

        async def send_with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                response["status"] = message["status"]
                response["started"] = True
                headers = MutableHeaders(scope=message)
                headers["X-Request-ID"] = request_id
                headers["X-Content-Type-Options"] = "nosniff"
            await send(message)

        try:
            await self.app(scope, receive, send_with_headers)
        except Exception as exc:
            message = failure_message(scope)
            log_error(scope, exc, message)
            if response["started"]:
                raise  # too late to answer; the server closes the connection
            await error_body(500, message)(scope, receive, send_with_headers)
        finally:
            path = route_template(scope)
            level = (
                logging.DEBUG
                if path == "/health" and scope.get("method") == "GET"
                else logging.INFO
            )
            log_event(
                logger,
                level,
                "request",
                request_id=request_id,
                method=scope.get("method"),
                path=path,
                status=response["status"],
                duration_ms=round((time.perf_counter() - started_at) * 1000, 2),
            )
