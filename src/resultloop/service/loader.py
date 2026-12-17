"""Load a CSV results file (WF1; BR1.1-BR1.6, BR2.x, BR4.2, BR5.4; U2's
Clear existing / Add on top, duplicate matching and missing-information flags,
BR7.1-BR10.2).

Checks run in order and stop at the first failure; nothing reaches storage
until every check passes. Error messages are fixed sentences that never echo
file content (security-design). The file is read and classified in full
(add / update / reject / flag) before any write transaction opens (BR8.6,
NFR Design Q3); storing every row happens together in one transaction.
"""

from __future__ import annotations

import csv
import io
import json
import logging
import re
import uuid
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from typing import Any

from resultloop.errors import LOAD_FAILED_MESSAGE, MODE_MESSAGE, LoadRefused, StorageError
from resultloop.service.banding import band, missing_information
from resultloop.service.upload_reader import LIMIT_MESSAGE
from resultloop.storage.repository import LoadPlan, Repository
from resultloop.storage.tables import TEMPLATE_COLUMNS

logger = logging.getLogger("resultloop.load")

MAX_DATA_ROWS = 5000
EMPTY_FILE_MESSAGE = "The file is empty."
NOT_CSV_MESSAGE = "The file is not a valid CSV file."
NO_PATIENT_ID_MESSAGE = "The file is missing its header row or the patient_id column."
NO_PATIENT_ID_REASON = "No patient ID"  # BR8.5's only rejection reason

# BR7.1/entities.md LoadRequest.mode: the two allowed values, carried on the
# same request as the file.
MODE_CLEAR_EXISTING = "clear_existing"
MODE_ADD_ON_TOP = "add_on_top"
_MODES = (MODE_CLEAR_EXISTING, MODE_ADD_ON_TOP)

# entities.md Result.identity_for_matching (BR7.3): compared exactly as
# stored, never trimmed or normalized.
_MATCH_FIELDS = ("patient_id", "test_type", "date_ordered", "lab")

# BR7.5: a positive whole number of contact attempts, no sign, no leading zero.
_POSITIVE_INT = re.compile(r"[1-9][0-9]*")
_NO_RESPONSE = "no response"


@dataclass(frozen=True)
class RejectedRow:
    """A row that could not be stored at all (entities.md RejectedRow; BR8.5)."""

    row_number: int
    reason: str


@dataclass(frozen=True)
class LoadReport:
    """BR10.2: rows_read = results_added + results_updated + len(rows_rejected)."""

    rows_read: int
    rows_stored: int
    rows_skipped: int
    results_added: int = 0
    results_updated: int = 0
    rows_rejected: list[RejectedRow] = field(default_factory=list)
    rows_flagged: int = 0


def log_load(
    request_id: str | None,
    outcome: str,
    *,
    mode: str | None = None,
    report: LoadReport | None = None,
    message: str | None = None,
) -> None:
    """The ``load`` event (observability-design; NFR9.8-9.11). Counts only;
    ``rows_rejected`` is logged as a count, never the per-row list, so no
    row number or reason string reaches the log.

    Event fields travel in ``extra["log_fields"]``; the JSON formatter keeps
    only the allow-listed ones (NFR9.4).
    """
    fields: dict[str, Any] = {"event": "load", "request_id": request_id, "outcome": outcome}
    if mode is not None:
        fields["mode"] = mode
    if report is not None:
        fields.update(
            rows_read=report.rows_read,
            rows_stored=report.rows_stored,
            rows_skipped=report.rows_skipped,
            results_added=report.results_added,
            results_updated=report.results_updated,
            rows_rejected=len(report.rows_rejected),
            rows_flagged=report.rows_flagged,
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


def _validate_mode(mode: str | None) -> str:
    """BR7.1, NFR6.8: mode is checked before the match-lookup query opens or
    any data row is read.
    """
    if mode not in _MODES:
        raise LoadRefused(400, MODE_MESSAGE)
    return mode


def _match_key(fields: dict[str, str | None]) -> tuple[str, str, str, str]:
    return tuple(fields.get(name) or "" for name in _MATCH_FIELDS)  # type: ignore[return-value]


def _merge_non_blank(stored: dict[str, Any], incoming: dict[str, str | None]) -> dict[str, Any]:
    """BR7.4: only the incoming row's non-blank fields overwrite the stored
    row; the stored id is never touched here.
    """
    merged = dict(stored)
    for column in TEMPLATE_COLUMNS:
        value = incoming.get(column)
        if value is not None and value.strip() != "":
            merged[column] = value
    return merged


def _ledger_rows_for(stored_row: dict[str, Any], recorded_at: str) -> list[dict[str, Any]]:
    """BR7.5: a row seeds one fresh file-sourced LedgerEntry per contact
    attempt only when contact_attempts is a positive whole number and
    contact_outcome reads "no response" (case-insensitive); otherwise none.
    """
    attempts_text = (stored_row.get("contact_attempts") or "").strip()
    outcome = (stored_row.get("contact_outcome") or "").strip().casefold()
    if not _POSITIVE_INT.fullmatch(attempts_text) or outcome != _NO_RESPONSE:
        return []
    count = int(attempts_text)
    return [
        {
            "entry_id": str(uuid.uuid4()),
            "patient_id": stored_row["patient_id"],
            "result_id": stored_row["result_id"],
            "test_type": stored_row.get("test_type"),
            "entry": "No response",
            "source": "file",
            "recorded_at": recorded_at,
        }
        for _ in range(count)
    ]


def _band_and_flags(fields: dict[str, Any], as_of: date) -> tuple[str, list[str]]:
    flags = missing_information(fields, as_of)
    return band(fields), flags


def _parse_csv(body: bytes) -> tuple[list[dict[str, Any]], int]:
    """Decode and read every data row into a positional field dict, keeping
    text exactly as read (BR8.7). Does not classify or band rows.
    """
    if len(body) == 0:  # BR8.1: checked before any decode/parse attempt.
        raise LoadRefused(400, EMPTY_FILE_MESSAGE)
    text = _decode(body)
    if text.strip() == "":  # BR8.1: decodes fine but carries no content.
        raise LoadRefused(400, EMPTY_FILE_MESSAGE)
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
        for record in reader:
            rows_read += 1
            if rows_read > MAX_DATA_ROWS:  # BR8.4, whatever the front end checked
                raise LoadRefused(413, LIMIT_MESSAGE)
            fields: dict[str, str | None] = {column: None for column in TEMPLATE_COLUMNS}
            for column, index in positions.items():
                if index < len(record):
                    fields[column] = record[index]  # kept exactly as read (BR8.7)
            # header = row 1 (BR3.2); this data row's number for BR8.5's RejectedRow.
            fields["_row_number"] = rows_read + 1
            rows.append(fields)
    except csv.Error as exc:
        raise LoadRefused(400, NOT_CSV_MESSAGE) from exc
    return rows, rows_read


@dataclass
class _Classified:
    plan: LoadPlan
    report: LoadReport


def _classify(
    raw_rows: list[dict[str, Any]], rows_read: int, mode: str, repository: Repository, as_of: date
) -> _Classified:
    """The read-only classify phase (BR8.6, BR10.1): decides add / update /
    reject and the missing-information flags for every row, with no write to
    storage yet.
    """
    rejected: list[RejectedRow] = []
    candidates: list[dict[str, Any]] = []
    for fields in raw_rows:
        patient_id = fields.get("patient_id")
        if patient_id is None or not patient_id.strip():  # BR8.5
            rejected.append(
                RejectedRow(row_number=fields["_row_number"], reason=NO_PATIENT_ID_REASON)
            )
            continue
        candidates.append(fields)

    matches: dict[tuple[str, str, str, str], dict[str, Any]] = {}
    if mode == MODE_ADD_ON_TOP and candidates:
        matches = repository.find_matches([_match_key(row) for row in candidates])

    recorded_at = datetime.now(UTC).isoformat()
    added_rows: list[dict[str, Any]] = []
    updated_rows: list[dict[str, Any]] = []
    ledger_delete_result_ids: list[str] = []
    ledger_insert_rows: list[dict[str, Any]] = []
    rows_flagged = 0

    for fields in candidates:
        stored_match = matches.get(_match_key(fields)) if mode == MODE_ADD_ON_TOP else None
        if stored_match is not None:
            merged = _merge_non_blank(stored_match, fields)
            merged["band"], flags = _band_and_flags(merged, as_of)
            merged["missing_information"] = json.dumps(flags)
            updated_rows.append(merged)
            stored_row = merged
        else:
            new_row = {column: fields.get(column) for column in TEMPLATE_COLUMNS}
            new_row["band"], flags = _band_and_flags(new_row, as_of)
            new_row["missing_information"] = json.dumps(flags)
            new_row["result_id"] = str(uuid.uuid4())
            new_row["row_number"] = fields["_row_number"]
            added_rows.append(new_row)
            stored_row = new_row
        if flags:
            rows_flagged += 1
        ledger_delete_result_ids.append(stored_row["result_id"])
        ledger_insert_rows.extend(_ledger_rows_for(stored_row, recorded_at))

    plan = LoadPlan(
        clear=(mode == MODE_CLEAR_EXISTING),
        added_rows=added_rows,
        updated_rows=updated_rows,
        ledger_delete_result_ids=ledger_delete_result_ids,
        ledger_insert_rows=ledger_insert_rows,
    )
    report = LoadReport(
        rows_read=rows_read,
        rows_stored=len(added_rows) + len(updated_rows),
        rows_skipped=len(rejected),
        results_added=len(added_rows),
        results_updated=len(updated_rows),
        rows_rejected=rejected,
        rows_flagged=rows_flagged,
    )
    return _Classified(plan=plan, report=report)


def load(
    body: bytes, repository: Repository, mode: str | None, request_id: str | None = None
) -> LoadReport:
    """Validate mode (BR7.1), check and classify the file, then write every
    added/updated Result and LedgerEntry together, all-or-nothing (BR8.6).
    """
    try:
        validated_mode = _validate_mode(mode)
    except LoadRefused as exc:
        log_load(request_id, "refused", mode=mode, message=exc.message)
        raise
    try:
        raw_rows, rows_read = _parse_csv(body)
    except LoadRefused as exc:
        log_load(request_id, "refused", mode=validated_mode, message=exc.message)
        raise
    classified = _classify(raw_rows, rows_read, validated_mode, repository, date.today())
    report = classified.report
    try:
        repository.apply_load(classified.plan)
    except StorageError:
        nothing_stored = LoadReport(
            rows_read=report.rows_read,
            rows_stored=0,
            rows_skipped=report.rows_skipped,
            rows_rejected=report.rows_rejected,
        )
        log_load(
            request_id,
            "failed",
            mode=validated_mode,
            report=nothing_stored,
            message=LOAD_FAILED_MESSAGE,
        )
        raise
    log_load(request_id, "stored", mode=validated_mode, report=report)
    return report
