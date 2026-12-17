import io
import json
import logging

import pytest
from fastapi.testclient import TestClient

from conftest import build_csv, five_row_csv, matching_row, synthetic_row, upload
from resultloop.errors import StorageError
from resultloop.logging_setup import APP_LOGGER, JsonFormatter


@pytest.fixture
def log_lines():
    """Formatted JSON lines from the app's logger, as they reach standard output."""
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(JsonFormatter())
    logger = logging.getLogger(APP_LOGGER)
    logger.addHandler(handler)

    def read() -> list[dict]:
        return [json.loads(line) for line in stream.getvalue().splitlines()]

    read.raw = stream  # type: ignore[attr-defined]
    yield read
    logger.removeHandler(handler)


def _events(lines, event):
    return [line for line in lines if line.get("event") == event]


def test_every_line_is_json_with_the_base_fields(client, log_lines):
    upload(client, five_row_csv())
    client.get("/worklist")
    client.get("/missing")
    lines = log_lines()
    assert lines
    for line in lines:
        assert {"timestamp", "level", "event"} <= set(line)


def test_request_id_header_matches_the_logged_request(client, log_lines):
    response = client.get("/worklist", headers={"X-Request-ID": "injected<script>"})
    (request_line,) = _events(log_lines(), "request")
    assert request_line["request_id"] == response.headers["x-request-id"]
    assert request_line["request_id"] != "injected<script>"
    assert request_line["path"] == "/worklist"
    assert request_line["status"] == 200
    assert request_line["method"] == "GET"
    assert isinstance(request_line["duration_ms"], float | int)


def test_load_event_per_outcome(client, log_lines, monkeypatch):
    upload(client, five_row_csv(), mode="clear_existing")
    upload(client, "name\r\nTest Patient A\r\n", mode="clear_existing")
    monkeypatch.setattr(
        client.app.state.repository,
        "apply_load",
        lambda _plan: (_ for _ in ()).throw(StorageError("Storing the loaded results failed.")),
    )
    upload(client, five_row_csv(), mode="clear_existing")
    loads = _events(log_lines(), "load")
    assert [line["outcome"] for line in loads] == ["stored", "refused", "failed"]
    stored, refused, failed = loads
    assert (stored["rows_read"], stored["rows_stored"], stored["rows_skipped"]) == (5, 5, 0)
    assert stored["level"] == "info" and "message" not in stored
    assert refused["message"] == "The file is missing its header row or the patient_id column."
    assert failed["level"] == "warning"
    assert failed["message"] == "The file could not be loaded. Nothing was changed."
    assert failed["rows_stored"] == 0
    assert all(line["request_id"] for line in loads)
    (error,) = _events(log_lines(), "error")
    assert error["error_type"] == "StorageError"


# ---- U2: mode, the five new counts, and NFR9.9-9.11 (never a row value) ----


def test_mixed_outcome_load_event_carries_all_ten_fields(client, log_lines):
    upload(client, build_csv([synthetic_row(1, value="13.5")]), mode="clear_existing")
    rows = [
        matching_row(1, value="8.9"),
        synthetic_row(2),
        synthetic_row(3, patient_id=""),
        synthetic_row(4, test_type="Unknown Test"),
    ]
    upload(client, build_csv(rows), mode="add_on_top")
    (loaded,) = [line for line in _events(log_lines(), "load") if line["mode"] == "add_on_top"]
    for key in (
        "request_id",
        "mode",
        "rows_read",
        "rows_stored",
        "rows_skipped",
        "results_added",
        "results_updated",
        "rows_rejected",
        "rows_flagged",
        "outcome",
    ):
        assert key in loaded, key
    assert loaded["rows_rejected"] == 1  # a count, never the per-row list (NFR9.10)
    assert isinstance(loaded["rows_rejected"], int)


def test_load_event_never_carries_a_row_number_reason_or_field_value(client, log_lines):
    rows = [
        synthetic_row(1, patient_name="Test Patient Zebracorn", value="8.123"),
        synthetic_row(2, patient_id=""),  # rejected; reason text must not leak
        synthetic_row(3, test_type="Unknown Test"),  # flagged; reason text must not leak
    ]
    upload(client, build_csv(rows), mode="clear_existing")
    text = log_lines.raw.getvalue()
    for secret in ("Zebracorn", "8.123", "No patient ID", "Unknown test type"):
        assert secret not in text


@pytest.mark.parametrize("mode", ["clear_existing", "add_on_top"])
def test_logged_mode_matches_the_requested_mode(client, log_lines, mode):
    upload(client, five_row_csv(), mode=mode)
    (loaded,) = _events(log_lines(), "load")
    assert loaded["mode"] == mode


def test_no_patient_name_or_value_appears(client, log_lines):
    rows = [
        synthetic_row(1, patient_name="Test Patient Zebracorn", value="8.123"),
        synthetic_row(2, patient_name="Test Patient Quokkaline", patient_id="SYN-4242"),
    ]
    upload(client, build_csv(rows))
    client.get("/worklist")
    client.get("/patients/SYN-7777/ledger")
    text = log_lines.raw.getvalue()
    for secret in ("Zebracorn", "Quokkaline", "8.123", "SYN-4242", "SYN-7777"):
        assert secret not in text


def test_ledger_route_logs_the_template_never_the_id(client, log_lines):
    client.get("/patients/SYN-0001/ledger")
    (request_line,) = _events(log_lines(), "request")
    assert request_line["path"] == "/patients/{patient_id}/ledger"
    assert request_line["status"] == 501
    client.get("/patients/SYN-0001/nothing-here")
    assert _events(log_lines(), "request")[-1]["path"] == "unmatched"


def test_health_logs_at_debug_only(app_factory, log_lines):
    with TestClient(app_factory(log_level="info")) as client:
        assert client.get("/health").status_code == 200
    assert _events(log_lines(), "request") == []
    with TestClient(app_factory(log_level="debug")) as client:
        client.get("/health")
    (request_line,) = _events(log_lines(), "request")
    assert request_line["level"] == "debug"
    assert request_line["path"] == "/health"


def test_log_level_comes_from_the_environment(app_factory, log_lines, monkeypatch):
    from resultloop.config import Settings

    monkeypatch.setenv("RESULTLOOP_LOG_LEVEL", "warning")
    settings = Settings.from_env()
    with TestClient(app_factory(log_level=settings.log_level)) as client:
        client.get("/worklist")
        upload(client, "name\r\nTest Patient A\r\n")
    assert _events(log_lines(), "request") == []
    assert _events(log_lines(), "load") == []
    assert logging.getLogger(APP_LOGGER).level == logging.WARNING
