"""Configuration, read once from environment variables (NFR6.4, NFR9.7).

No layer reads the environment on its own: the app factory calls
``Settings.from_env()`` once and passes the result down.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass

DEFAULT_DB_PATH = "./data/resultloop.db"
DEFAULT_ALLOWED_ORIGINS = "http://localhost:5173"
DEFAULT_LOG_LEVEL = "info"

_VALID_LOG_LEVELS = ("debug", "info", "warning", "error", "critical")


class ConfigError(ValueError):
    """A setting is not usable; the app refuses to start."""


@dataclass(frozen=True)
class Settings:
    db_path: str = DEFAULT_DB_PATH
    allowed_origins: tuple[str, ...] = (DEFAULT_ALLOWED_ORIGINS,)
    log_level: str = DEFAULT_LOG_LEVEL
    busy_timeout_ms: int = 5000

    def __post_init__(self) -> None:
        if not self.db_path.strip():
            raise ConfigError("RESULTLOOP_DB_PATH must not be empty.")
        for origin in self.allowed_origins:
            # NFR6.5: a wildcard origin is never accepted.
            if "*" in origin:
                raise ConfigError("RESULTLOOP_ALLOWED_ORIGINS must not contain '*'.")
        if self.log_level not in _VALID_LOG_LEVELS:
            raise ConfigError(
                f"RESULTLOOP_LOG_LEVEL must be one of {', '.join(_VALID_LOG_LEVELS)}."
            )

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None) -> Settings:
        env = os.environ if environ is None else environ
        db_path = env.get("RESULTLOOP_DB_PATH", "").strip() or DEFAULT_DB_PATH
        origins_raw = env.get("RESULTLOOP_ALLOWED_ORIGINS", "").strip() or DEFAULT_ALLOWED_ORIGINS
        origins = tuple(o.strip() for o in origins_raw.split(",") if o.strip())
        log_level = (env.get("RESULTLOOP_LOG_LEVEL", "").strip() or DEFAULT_LOG_LEVEL).lower()
        return cls(db_path=db_path, allowed_origins=origins, log_level=log_level)
