import pytest

from resultloop.config import (
    DEFAULT_ALLOWED_ORIGINS,
    DEFAULT_DB_PATH,
    DEFAULT_LOG_LEVEL,
    ConfigError,
    Settings,
)


def test_defaults_when_environment_is_empty():
    settings = Settings.from_env({})
    assert settings.db_path == DEFAULT_DB_PATH
    assert settings.allowed_origins == (DEFAULT_ALLOWED_ORIGINS,)
    assert settings.log_level == DEFAULT_LOG_LEVEL
    assert settings.busy_timeout_ms == 5000


def test_environment_overrides_defaults():
    settings = Settings.from_env(
        {
            "RESULTLOOP_DB_PATH": "/srv/resultloop/other.db",
            "RESULTLOOP_ALLOWED_ORIGINS": "http://localhost:5173, https://demo.example.test",
            "RESULTLOOP_LOG_LEVEL": "WARNING",
        }
    )
    assert settings.db_path == "/srv/resultloop/other.db"
    assert settings.allowed_origins == ("http://localhost:5173", "https://demo.example.test")
    assert settings.log_level == "warning"


def test_wildcard_origin_is_refused():
    with pytest.raises(ConfigError, match=r"\*"):
        Settings.from_env({"RESULTLOOP_ALLOWED_ORIGINS": "*"})


def test_wildcard_among_several_origins_is_refused():
    with pytest.raises(ConfigError):
        Settings(allowed_origins=("http://localhost:5173", "https://*.example.test"))


def test_unknown_log_level_is_refused():
    with pytest.raises(ConfigError, match="RESULTLOOP_LOG_LEVEL"):
        Settings.from_env({"RESULTLOOP_LOG_LEVEL": "chatty"})
