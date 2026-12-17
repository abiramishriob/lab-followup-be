"""Shared fixtures. Every value here is synthetic (BR5.5): fake names such as
"Test Patient A", IDs ``SYN-0001``-``SYN-9999``, "Synthetic Lab", "Dr Example".
"""

from __future__ import annotations

import csv
import io
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

TEMPLATE_COLUMNS: tuple[str, ...] = (
    "patient_id",
    "patient_name",
    "test_type",
    "value",
    "unit",
    "lab_range",
    "lab",
    "ordering_clinician",
    "date_ordered",
    "date_resulted",
    "date_reviewed",
    "followup_action",
    "followup_note",
    "urgency_note",
    "contact_attempts",
    "contact_outcome",
)

_LETTERS = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"


def synthetic_row(index: int = 1, **overrides: str) -> dict[str, str]:
    """One synthetic, NotAbnormal Haemoglobin row; override any field."""
    row = {column: "" for column in TEMPLATE_COLUMNS}
    row.update(
        patient_id=f"SYN-{index:04d}",
        patient_name=f"Test Patient {_LETTERS[(index - 1) % 26]}",
        test_type="Haemoglobin",
        value="13.5",
        unit="g/dL",
        lab_range="12.0-17.0",
        lab="Synthetic Lab",
        ordering_clinician="Dr Example",
        date_ordered="2026-12-01",
        date_resulted="2026-12-02",
    )
    row.update(overrides)
    return row


def matching_row(index: int = 1, **overrides: str) -> dict[str, str]:
    """A file row that matches a ``synthetic_row`` of the same index (BR7.3:
    patient_id, test_type, date_ordered and lab identical), with every other
    field blank unless overridden, so a load exercises BR7.4's "blank incoming
    fields keep the stored value" merge.
    """
    row = {column: "" for column in TEMPLATE_COLUMNS}
    row.update(
        patient_id=f"SYN-{index:04d}",
        test_type="Haemoglobin",
        date_ordered="2026-12-01",
        lab="Synthetic Lab",
    )
    row.update(overrides)
    return row


def build_csv(
    rows: list[dict[str, str]], columns: tuple[str, ...] | list[str] = TEMPLATE_COLUMNS
) -> str:
    """CSV text with a header row; quoting handled by the csv module."""
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=list(columns), extrasaction="ignore")
    writer.writeheader()
    for row in rows:
        writer.writerow(row)
    return buffer.getvalue()


def five_row_rows() -> list[dict[str, str]]:
    """The skeleton fixture: 5 rows, exactly 2 Abnormal (Haemoglobin 8.9, Potassium 6.1)."""
    return [
        synthetic_row(
            1, test_type="Haemoglobin", value="8.9", unit="g/dL", date_resulted="2026-12-03"
        ),
        synthetic_row(
            2, test_type="Potassium", value="6.1", unit="mmol/L", date_resulted="2026-12-02"
        ),
        synthetic_row(3, test_type="HbA1c", value="5.2", unit="%", date_resulted="2026-12-02"),
        synthetic_row(
            4, test_type="Creatinine", value="0.9", unit="mg/dL", date_resulted="2026-12-04"
        ),
        synthetic_row(
            5,
            test_type="Chest CT scan",
            value="No finding",
            unit="finding",
            date_resulted="2026-12-05",
        ),
    ]


def five_row_csv() -> str:
    return build_csv(five_row_rows())


def many_rows_csv(count: int) -> str:
    """A generated synthetic file with ``count`` data rows, about 1 in 4 Abnormal."""
    rows = []
    for i in range(1, count + 1):
        value = "8.9" if i % 4 == 0 else "13.5"
        rows.append(
            synthetic_row(
                (i - 1) % 9999 + 1,
                value=value,
                date_resulted=f"2026-11-{(i % 28) + 1:02d}",
                followup_note="Synthetic note, with a comma",
            )
        )
    return build_csv(rows)


@pytest.fixture
def db_path(tmp_path: Path) -> Path:
    """A per-test database file inside a folder that does not exist yet."""
    return tmp_path / "db" / "resultloop.db"


@pytest.fixture
def make_settings(db_path: Path) -> Callable[..., Any]:
    def _make(**overrides: Any) -> Any:
        from resultloop.config import Settings

        values: dict[str, Any] = {"db_path": str(db_path)}
        values.update(overrides)
        return Settings(**values)

    return _make


@pytest.fixture
def app_factory(make_settings: Callable[..., Any]) -> Iterator[Callable[..., Any]]:
    """``create_app(settings)``; every app built here has its storage closed afterwards."""
    built: list[Any] = []

    def _factory(**overrides: Any) -> Any:
        from resultloop.main import create_app

        app = create_app(make_settings(**overrides))
        built.append(app)
        return app

    yield _factory
    for app in built:
        storage = getattr(app.state, "storage", None)
        if storage is not None:
            storage.dispose()


@pytest.fixture
def client(app_factory: Callable[..., Any]) -> Iterator[Any]:
    from fastapi.testclient import TestClient

    with TestClient(app_factory()) as test_client:
        yield test_client


def upload(
    client: Any,
    text: str | bytes,
    *,
    field: str = "file",
    origin: str | None = None,
    mode: str | None = "clear_existing",
) -> Any:
    """POST a CSV to /results/load as multipart form data.

    ``mode`` defaults to ``"clear_existing"`` so every call written before U2
    keeps its old, always-replace meaning unless a test passes ``mode``
    explicitly (U2's new default parameter; pass ``mode=None`` to omit it).
    """
    content = text.encode("utf-8") if isinstance(text, str) else text
    headers = {"Origin": origin} if origin else {}
    data = {"mode": mode} if mode is not None else {}
    return client.post(
        "/results/load",
        files={field: ("synthetic.csv", content, "text/csv")},
        data=data,
        headers=headers,
    )
