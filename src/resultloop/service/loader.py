"""Load a CSV results file (WF1; BR1.1-BR1.6, BR2.x, BR4.2, BR5.4).

Checks run in order and stop at the first failure; nothing reaches storage
until every check passes. Error messages are fixed sentences that never echo
file content (security-design).
"""

from __future__ import annotations

import csv
import io
import logging
import uuid
from dataclasses import dataclass
from typing import Any

from resultloop.errors import LOAD_FAILED_MESSAGE, LoadRefused, StorageError
from resultloop.service.banding import band
from resultloop.service.upload_reader import LIMIT_MESSAGE
from resultloop.storage.repository import Repository
from resultloop.storage.tables import TEMPLATE_COLUMNS

logger = logging.getLogger("resultloop.load")

MAX_DATA_ROWS = 5000
NOT_CSV_MESSAGE = "The file could not be read as CSV text."
NO_PATIENT_ID_MESSAGE = "The file has no patient_id column."


@dataclass(frozen=True)
class LoadReport:
    """BR1.5: rows_read = rows_stored + rows_skipped."""

    rows_read: int
    rows_stored: int
    rows_skipped: int


def log_load(
    request_id: str | None,
    outcome: str,
    *,
    report: LoadReport | None = None,
    message: str | None = None,
) -> None:
    """The ``load`` event (observability-design). Counts only; never a row value.

    Event fields travel in ``extra["log_fields"]``; the JSON formatter keeps
    only the allow-listed ones (NFR9.4).
    """
    fields: dict[str, Any] = {"event": "load", "request_id": request_id, "outcome": outcome}
    if report is not None:
        fields.update(
            rows_read=report.rows_read,
            rows_stored=report.rows_stored,
            rows_skipped=report.rows_skipped,
        )
    if message is not None:
        fields["message"] = message
    level = logging.WARNING if outcome == "failed" else logging.INFO
    logger.log(level, "load %s", outcome, extra={"log_fields": fields})


def _decode(body: bytes) -> str:
    try:
        return body.decode("utf-8", errors="strict")
    except UnicodeDecodeError as exc:
        raise LoadRefused(400, NOT_CSV_MESSAGE) from exc


def parse_rows(body: bytes) -> tuple[list[dict[str, Any]], LoadReport]:
    """Decode, parse, check and band every row in memory (at most 5,000)."""
    text = _decode(body)
    # newline="" keeps line breaks inside quoted fields exactly as read (BR1.4).
    reader = csv.reader(io.StringIO(text, newline=""))
    try:
        header = next(reader, None)
        if header is None:
            raise LoadRefused(400, NO_PATIENT_ID_MESSAGE)
        names = [name.strip() for name in header]
        if "patient_id" not in names:
            raise LoadRefused(400, NO_PATIENT_ID_MESSAGE)
        positions = {column: names.index(column) for column in TEMPLATE_COLUMNS if column in names}

        rows: list[dict[str, Any]] = []
        rows_read = 0
        skipped = 0
        for record in reader:
            rows_read += 1
            if rows_read > MAX_DATA_ROWS:  # BR1.6, whatever the front end checked
                raise LoadRefused(413, LIMIT_MESSAGE)
            fields: dict[str, str | None] = {column: None for column in TEMPLATE_COLUMNS}
            for column, index in positions.items():
                if index < len(record):
                    fields[column] = record[index]  # kept exactly as read (BR1.4)
            patient_id = fields["patient_id"]
            if patient_id is None or not patient_id.strip():  # BR1.3
                skipped += 1
                continue
            rows.append(
                {
                    **fields,
                    "result_id": str(uuid.uuid4()),
                    # Record count with the header as row 1; U2 settles
                    # numbering for quoted fields spanning several lines.
                    "row_number": rows_read + 1,
                    "band": band(fields),
                }
            )
    except csv.Error as exc:
        raise LoadRefused(400, NOT_CSV_MESSAGE) from exc
    return rows, LoadReport(rows_read=rows_read, rows_stored=len(rows), rows_skipped=skipped)


def load(body: bytes, repository: Repository, request_id: str | None = None) -> LoadReport:
    """Check and band the file, then replace every stored Result (BR1.2)."""
    try:
        rows, report = parse_rows(body)
    except LoadRefused as exc:
        log_load(request_id, "refused", message=exc.message)
        raise
    try:
        repository.replace_all(rows)  # one all-or-nothing transaction (BR4.2)
    except StorageError:
        nothing_stored = LoadReport(report.rows_read, 0, report.rows_skipped)
        log_load(request_id, "failed", report=nothing_stored, message=LOAD_FAILED_MESSAGE)
        raise
    log_load(request_id, "stored", report=report)
    return report
