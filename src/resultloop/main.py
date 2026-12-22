"""App factory (logical-components "App factory").

Run with:
    uv run uvicorn resultloop.main:app --app-dir src --workers 1 --no-access-log \
        --log-config logging.json --port 8000

``app`` is built on first access (module ``__getattr__``), so importing
``create_app`` never opens a database.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import Any

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from resultloop import __version__
from resultloop.api.routes import router
from resultloop.api.schemas import MarkRequest
from resultloop.config import Settings
from resultloop.errors import StorageError, register_handlers
from resultloop.logging_setup import configure_logging, log_event
from resultloop.middleware import RequestMiddleware
from resultloop.storage.engine import open_storage
from resultloop.storage.repository import Repository

logger = logging.getLogger("resultloop.startup")

API_TITLE = "ResultLoop API"
API_DESCRIPTION = (
    "Shared contract between the ResultLoop front end and back end. Synthetic data only. "
    "Bands are demo sorting labels from the team catalogue, never a clinical judgement."
)


def _openapi_with_declared_shapes(app: FastAPI):
    """Adds shapes declared only for not-built routes (MarkRequest) to the schema,
    and drops FastAPI's default 422 answers: validation errors are answered as
    400 ``{message}`` (security-design "One error shape everywhere").
    """

    def openapi() -> dict[str, Any]:
        if app.openapi_schema:
            return app.openapi_schema
        schema = FastAPI.openapi(app)
        for operations in schema.get("paths", {}).values():
            for operation in operations.values():
                operation.get("responses", {}).pop("422", None)
        components = schema.setdefault("components", {}).setdefault("schemas", {})
        components.pop("HTTPValidationError", None)
        components.pop("ValidationError", None)
        components["MarkRequest"] = MarkRequest.model_json_schema(
            ref_template="#/components/schemas/{model}"
        )
        app.openapi_schema = schema
        return schema

    return openapi


def create_app(settings: Settings) -> FastAPI:
    configure_logging(settings.log_level)
    try:
        storage = open_storage(settings.db_path, busy_ms=settings.busy_timeout_ms)
    except StorageError as exc:
        # Never start in a state where loads would fail silently.
        log_event(logger, logging.ERROR, "startup", outcome="failed", message=str(exc))
        raise

    app = FastAPI(title=API_TITLE, version=__version__, description=API_DESCRIPTION)
    app.state.settings = settings
    app.state.storage = storage
    app.state.repository = Repository(storage)
    # BR18.5: the clock is injected so tests can fix or step it.
    app.state.now = lambda: datetime.now(UTC)
    app.include_router(router)
    register_handlers(app)

    # Added first = inner; CORS added last = outermost, so every answer built
    # below it, error answers included, carries the allow header.
    app.add_middleware(RequestMiddleware)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=list(settings.allowed_origins),
        allow_methods=["GET", "POST", "DELETE"],
        allow_headers=["Content-Type"],
        allow_credentials=False,
        expose_headers=["X-Request-ID"],
    )
    app.openapi = _openapi_with_declared_shapes(app)  # type: ignore[method-assign]
    log_event(logger, logging.INFO, "startup", outcome="started")
    return app


def __getattr__(name: str) -> Any:
    if name == "app":
        built = create_app(Settings.from_env())
        globals()["app"] = built
        return built
    raise AttributeError(name)
